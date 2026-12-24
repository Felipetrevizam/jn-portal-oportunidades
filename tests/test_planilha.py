"""Fonte que publica a lista de editais como planilha (FAPEG)."""

import io
import unittest
import unittest.mock
import zipfile
from datetime import date

from funding_intelligence.adapters.generico import AdaptadorGenerico, Config
from funding_intelligence.planilha import ler_primeira_aba

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/package/2006/relationships"
LINK = "https://goias.gov.br/fapeg/chamada-19-2026/"
PAGINA = b'<main><div data-original-url="/fapeg/editais.xlsx"><p>Carregando dados</p></div></main>'


def planilha(titulo: str = "Descri\u00e7\u00e3o", com_linha: bool = True) -> bytes:
    textos = ["N\u00ba", titulo, "Link", "19/2026", "Apoio a Hubs de Inova\u00e7\u00e3o", "ABRIR"]
    linha = (
        '<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" t="s"><v>4</v></c><c r="C2" t="s"><v>5</v></c></row>'
        if com_linha else ""
    )
    partes = {
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{R}"><sheets><sheet name="Abertas" r:id="rId7"/><sheet name="Outras" r:id="rId8"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{P}"><Relationship Id="rId8" Target="worksheets/sheet1.xml"/><Relationship Id="rId7" Target="worksheets/sheet3.xml"/></Relationships>',
        "xl/sharedStrings.xml": f'<sst xmlns="{MAIN}">' + "".join(f"<si><t>{t}</t></si>" for t in textos) + "</sst>",
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{MAIN}"/>',
        "xl/worksheets/sheet3.xml": f'<worksheet xmlns="{MAIN}" xmlns:r="{R}"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>{linha}<row r="3"><c r="C3"/></row></sheetData><hyperlinks><hyperlink ref="C2" r:id="rId1"/></hyperlinks></worksheet>',
        "xl/worksheets/_rels/sheet3.xml.rels": f'<Relationships xmlns="{P}"><Relationship Id="rId1" Target="{LINK}"/></Relationships>',
    }
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w") as z:
        for nome, corpo in partes.items():
            z.writestr(nome, corpo)
    return saida.getvalue()


class Fonte(AdaptadorGenerico):
    config = Config(
        id="fapeg", nome="FAPEG", url="https://goias.gov.br/fapeg/abertas/", financiador="FAPEG",
        modo="planilha", vazio_valido=True, lista_abertas=True, detalhe=False, ler_pdf=False, pausa_s=0,
    )


class PlanilhaTests(unittest.TestCase):
    def coletar(self, pagina: bytes, xlsx: bytes) -> list[dict]:
        fonte = Fonte(today=date(2026, 12, 23))
        with unittest.mock.patch.object(fonte, "fetch_bytes", side_effect=[pagina, xlsx]) as baixar:
            itens = fonte.collect()
        self.assertEqual("https://goias.gov.br/fapeg/editais.xlsx", baixar.call_args_list[1].args[0])
        return itens

    def test_le_a_primeira_aba_do_livro_com_o_link_da_celula(self):
        linhas = ler_primeira_aba(planilha())
        self.assertEqual(1, len(linhas))
        self.assertEqual(("ABRIR", LINK), linhas[0]["Link"])

    def test_cada_linha_vira_uma_chamada(self):
        (item,) = self.coletar(PAGINA, planilha())
        self.assertEqual("fapeg-19-2026", item["id"])
        self.assertEqual(LINK, item["source"]["url"])
        self.assertEqual("open", item["status"])

    def test_planilha_vazia_e_resposta_valida(self):
        self.assertEqual([], self.coletar(PAGINA, planilha(com_linha=False)))

    def test_pagina_ou_coluna_que_mudou_e_erro(self):
        with self.assertRaisesRegex(ValueError, "coluna"):
            self.coletar(PAGINA, planilha(titulo="Objeto"))
        with self.assertRaisesRegex(ValueError, "planilha"):
            self.coletar(b"<main></main>", b"")


if __name__ == "__main__":
    unittest.main()
