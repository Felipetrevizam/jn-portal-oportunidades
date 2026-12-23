import importlib.util
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
spec = importlib.util.spec_from_file_location("editais_markdown", Path(__file__).resolve().parents[1] / "scripts" / "editais_markdown.py")
em = importlib.util.module_from_spec(spec)
spec.loader.exec_module(em)

from funding_intelligence.markdown_editais import paginas_sem_texto


def doc(title, url, published=None):
    return {"title": title, "url": url, "published": published}


class EscolhaDoEditalTests(unittest.TestCase):
    def test_prefere_rerratificacao_recente_a_manual_e_resultado(self):
        op = {"documents": [
            doc("Manual do Cliente", "https://x/manual.pdf"),
            doc("Regulamento", "https://x/reg.pdf/a", "2026-03-12"),
            doc("Rerratificação do Regulamento", "https://x/reg2.pdf/b", "2026-09-28"),
            doc("Resultado parcial", "https://x/res.pdf", "2026-10-13"),
        ]}
        self.assertEqual("https://x/reg2.pdf/b", em.pdf_do_edital(op)["url"])

    def test_sem_rotulo_usa_primeiro_pdf_que_nao_e_manual(self):
        op = {"documents": [doc("FAQ", "https://x/faq.pdf"), doc("Documento", "https://x/doc.pdf")]}
        self.assertEqual("https://x/doc.pdf", em.pdf_do_edital(op)["url"])

    def test_sem_pdf_nada_a_converter(self):
        self.assertIsNone(em.pdf_do_edital({"documents": [doc("Edital", "https://x/pagina")]}))

    def test_nome_de_arquivo_seguro(self):
        self.assertEqual("finep-1132029.md", em.nome_arquivo("finep-1132029"))
        self.assertNotIn("/", em.nome_arquivo("../../etc/passwd"))

    def test_pdf_invalido_nao_quebra_contagem_de_paginas(self):
        self.assertEqual((0, 0), paginas_sem_texto(b"isto nao e pdf"))


@unittest.skipUnless(importlib.util.find_spec("docling"), "Docling não instalado (só no job de editais)")
class ConversaoTests(unittest.TestCase):
    def test_pdf_minimo_vira_markdown(self):
        from funding_intelligence.markdown_editais import converter_pdf
        pdf = (Path(__file__).parent / "fixtures" / "editais" / "edital_minimo.pdf").read_bytes()
        conv = converter_pdf(pdf)
        self.assertIn("Data limite", conv.markdown)
        self.assertEqual(64, len(conv.sha256))


if __name__ == "__main__":
    unittest.main()


class DownloadTests(unittest.TestCase):
    def test_url_com_acento_e_ordinal_vira_ascii(self):
        url = em.url_segura("https://www.faperj.br/downloads/editais/Edital_Nº_25_2026 Pós.pdf?x=ç")
        url.encode("ascii")  # não pode levantar UnicodeEncodeError
        self.assertEqual(
            "https://www.faperj.br/downloads/editais/Edital_N%C2%BA_25_2026%20P%C3%B3s.pdf?x=%C3%A7", url
        )

    def test_url_ja_codificada_nao_e_codificada_de_novo(self):
        url = "https://x.gov.br/a%20b/Edital%20N%C2%BA%201.pdf?id=1&v=2"
        self.assertEqual(url, em.url_segura(url))

    def test_host_que_derrubou_a_conexao_e_pulado(self):
        import urllib.error

        hosts = em.HostsFora()
        self.assertFalse(hosts.fora("https://cnpq.br/a.pdf"))
        hosts.registrar("https://cnpq.br/a.pdf", urllib.error.URLError(ConnectionResetError(104, "reset")))
        self.assertTrue(hosts.fora("https://cnpq.br/b.pdf"))
        self.assertFalse(hosts.fora("https://finep.gov.br/c.pdf"))

    def test_erro_que_nao_e_de_rede_nao_tira_o_host(self):
        hosts = em.HostsFora()
        hosts.registrar("https://finep.gov.br/a.pdf", ValueError("não é PDF"))
        self.assertFalse(hosts.fora("https://finep.gov.br/b.pdf"))


class OrcamentoDeTempoTests(unittest.TestCase):
    def test_para_de_comecar_conversao_depois_do_limite(self):
        relogio = iter([0.0, 10 * 60, 41 * 60])
        orcamento = em.Orcamento(minutos=40, relogio=lambda: next(relogio))
        self.assertFalse(orcamento.esgotado())  # 10 min
        self.assertTrue(orcamento.esgotado())   # 41 min


class TetoPorEditalTests(unittest.TestCase):
    def test_reserva_tira_o_teto_de_um_edital_do_orcamento(self):
        relogio = iter([0.0, 26 * 60, 28 * 60])
        orcamento = em.Orcamento(minutos=35, relogio=lambda: next(relogio), reserva_minutos=8)
        self.assertFalse(orcamento.esgotado())  # 26 min: ainda cabe um edital de 8
        self.assertTrue(orcamento.esgotado())   # 28 min: não cabe mais

    @unittest.skipUnless(hasattr(em.signal, "SIGALRM"), "precisa de SIGALRM")
    def test_conversao_lenta_e_interrompida(self):
        import time as _t
        with self.assertRaises(em.TempoDoEditalEsgotado):
            with em.tempo_maximo(1):
                _t.sleep(3)

    def test_conversao_rapida_passa(self):
        with em.tempo_maximo(5):
            valor = 1 + 1
        self.assertEqual(2, valor)


class PlanoBTests(unittest.TestCase):
    def test_docling_falha_e_o_texto_sai_pelo_pypdf(self):
        from unittest import mock

        from funding_intelligence import markdown_editais as me

        pdf = (Path(__file__).parent / "fixtures" / "editais" / "edital_minimo.pdf").read_bytes()
        with mock.patch.object(me, "_docling", side_effect=RuntimeError("Pipeline StandardPdfPipeline failed")):
            conv = me.converter_pdf(pdf)
        self.assertEqual("pypdf", conv.conversor)
        self.assertIn("Data limite", conv.markdown)
        self.assertEqual(64, len(conv.sha256))

    def test_pdf_sem_texto_nao_tem_plano_b(self):
        from unittest import mock

        from funding_intelligence import markdown_editais as me

        with mock.patch.object(me, "_docling", side_effect=RuntimeError("falhou")), \
                mock.patch.object(me, "paginas_sem_texto", return_value=(3, 3)):
            with self.assertRaises(Exception):  # o erro do Docling (ou a falta dele) sobe
                me.converter_pdf(b"%PDF-1.4 escaneado")


class EditalNaPaginaTests(unittest.TestCase):
    def setUp(self):
        from funding_intelligence import edital_na_pagina as ep
        self.ep = ep

    def escolher(self, titulo, html, base="https://fap.example.br/edital/"):
        link = self.ep.escolher_pdf(titulo, self.ep.links_de_pdf(html, base))
        return link.url if link else None

    def test_download_sem_extensao_pelo_nome_do_arquivo_e_edital_antes_da_retificacao(self):
        # FAPT: links central.to.gov.br/download/N cujo texto é o nome do PDF.
        html = """
        <a href="https://central.to.gov.br/download/490077">Retificação_03_Edital 08.2026.FAPT.SEPLAN.pdf</a>
        <a href="https://central.to.gov.br/download/488361">Divulgação do resultado preliminar_Enquadramento.pdf</a>
        <a href="https://central.to.gov.br/download/488332">Retificação 002_EDITAL N. 2_2026 FAPT.SEPLAN _.pdf</a>
        <a href="https://central.to.gov.br/download/487270">EDITAL 08.2026 FAPT - Ampliação e manutenção_REDE DESER.pdf</a>
        <a href="https://central.to.gov.br/download/487266">ANEXO I - FORMULÁRIO DECLARAÇÃO DE ADIMPLÊNCIA.pdf</a>
        """
        self.assertEqual(
            "https://central.to.gov.br/download/487270",
            self.escolher("EDITAL 08/2026 - FAPT/SEPLAN - AMPLIAÇÃO E MANUTENÇÃO DA REDE DESER", html),
        )

    def test_desembrulha_visualizador_de_pdf(self):
        html = """
        <a href="https://www.fapema.br/wp-content/plugins/pdfjs/web/viewer.php?file=https://www.fapema.br/wp-content/uploads/2026/02/edital01-2026.pdf&amp;dButton=true">Edital</a>
        <a href="https://www.fapema.br/wp-content/plugins/pdfjs/web/viewer.php?file=https://www.fapema.br/up/RESULTADO-PARCIAL-Ed-n-01.26.pdf">Resultado</a>
        <a href="https://docs.google.com/viewerng/viewer?url=https%3A//plataforma.rnp.br/a/Chamada%20P%C3%BAblica.pdf%3FVersionId%3Dx">Ver</a>
        """
        self.assertEqual(
            "https://www.fapema.br/wp-content/uploads/2026/02/edital01-2026.pdf",
            self.escolher("EDITAL FAPEMA N° 01/2026 – AREC", html),
        )
        self.assertEqual(
            "https://plataforma.rnp.br/a/Chamada Pública.pdf?VersionId=x",
            self.escolher("Chamada Pública para P&D no projeto LibrasNET", html.split("\n", 3)[3]),
        )

    def test_listagem_nao_entrega_edital_de_outro_numero(self):
        # FAPES: a página de listagem do edital 26 só tinha o edital 30.
        html = '<a href="/media/Editais/edital_fapes_30_2026_manutencao.pdf">EDITAL FAPES Nº 30/2026</a>'
        self.assertIsNone(self.escolher("EDITAL FAPES Nº 26/2026 - CAPACITAÇÃO", html))

    def test_listagem_sem_numero_no_titulo_exige_palavra_propria(self):
        html = """<a href="/media/Editais/edital_fapes_30_2026_manutencao.pdf">EDITAL FAPES Nº 30/2026 - INFRAESTRUTURA</a>
        <a href="/media/chamada-sbep-2026-announcement.pdf">Chamada SBEP 2026 (Announcement)</a>"""
        links = self.ep.links_de_pdf(html, "https://fapes.es.gov.br/lista")
        azul = self.ep.escolher_pdf("CHAMADA TRANSNACIONAL CONJUNTA DA PARCERIA DE ECONOMIA AZUL", links, pagina_compartilhada=True)
        self.assertIsNone(azul)
        sbep = self.ep.escolher_pdf("Chamada SBEP 2026 (Announcement)", links, pagina_compartilhada=True)
        self.assertTrue(sbep.url.endswith("chamada-sbep-2026-announcement.pdf"))

    def test_pdf_qualquer_sem_cara_de_edital_nao_serve(self):
        html = '<a href="/static/Politica-de-Privacidade-do-Funbio.pdf">Política de Privacidade</a>'
        self.assertIsNone(self.escolher("Chamada de Projetos Articulação Institucional", html))

    def test_meta_refresh_da_fapesp(self):
        html = """<meta http-equiv="refresh" content="0; URL='https://fapesp.br/18389/call-for-proposals'"/>"""
        self.assertEqual(
            "https://fapesp.br/18389/call-for-proposals",
            self.ep.destino_meta_refresh(html, "https://fapesp.br/18389"),
        )

    def test_texto_da_pagina_so_o_miolo_e_so_se_for_longo(self):
        corpo = "".join(f"<p>Item {i} do edital com regras de elegibilidade e prazos de submissão.</p>" for i in range(60))
        html = f"""<html><body><nav><a href="/">Menu que muda todo dia</a></nav>
        <main><h2>Chamada de Propostas</h2>{corpo}<ul><li>Prazo: 03/12/2026</li></ul></main>
        <footer>Rodapé</footer></body></html>"""
        md = self.ep.texto_da_pagina(html)
        self.assertIn("## Chamada de Propostas", md)
        self.assertIn("- Prazo: 03/12/2026", md)
        self.assertNotIn("Menu que muda", md)
        self.assertNotIn("Rodapé", md)
        self.assertIsNone(self.ep.texto_da_pagina("<main><p>Inscrições abertas.</p></main>"))


class BuscaNaPaginaTests(unittest.TestCase):
    class Falso:
        def __init__(self, paginas):
            self.paginas = paginas

        def request_bytes(self, url, **_):
            return self.paginas[url].encode("utf-8")

    def test_pagina_compartilhada_nao_vira_edital_em_html(self):
        texto = "<main>" + "<p>Texto longo de uma listagem de editais abertos da fundação.</p>" * 80 + "</main>"
        op = {"id": "x", "title": "Edital 26/2026", "source": {"url": "https://fap.br/lista"}}
        baixador = self.Falso({"https://fap.br/lista": texto})
        self.assertIsNone(em.buscar_na_pagina(op, baixador, {"https://fap.br/lista"}))
        formato, doc = em.buscar_na_pagina(op, baixador, set())
        self.assertEqual("html", formato)
        self.assertEqual("https://fap.br/lista", doc["url"])

    def test_pdf_da_pagina_vem_antes_do_texto(self):
        html = '<main><a href="/up/edital-72-2026-game-dev.pdf">EDITAL Nº 72/2026</a></main>'
        op = {"id": "x", "title": "EDITAL Nº 72/2026 - SELEÇÃO", "source": {"url": "https://fapesq.rpp.br/e/72"}}
        formato, doc = em.buscar_na_pagina(op, self.Falso({"https://fapesq.rpp.br/e/72": html}), set())
        self.assertEqual(("pdf", "https://fapesq.rpp.br/up/edital-72-2026-game-dev.pdf"), (formato, doc["url"]))


class PrazoRelidoTests(unittest.TestCase):
    def test_edital_ja_convertido_ganha_o_prazo_corrigido(self):
        texto = "---\nconvertido_em: \"x\"\n---\nSubmissão das propostas até 26/02/2027. Prazo para recurso administrativo até 20/08/2027."
        with tempfile.TemporaryDirectory() as pasta:
            (Path(pasta) / "a.md").write_text(texto, encoding="utf-8")
            indice = {
                "a": {"arquivo": "a.md", "prazo_no_edital": "2027-08-20"},
                "sumiu": {"arquivo": "b.md", "prazo_no_edital": "2027-01-01"},
            }
            self.assertEqual(1, em.recalcular_prazos(indice, Path(pasta)))
            self.assertEqual(0, em.recalcular_prazos(indice, Path(pasta)))
        self.assertEqual("2027-02-26", indice["a"]["prazo_no_edital"])
        self.assertEqual("2027-01-01", indice["sumiu"]["prazo_no_edital"])
