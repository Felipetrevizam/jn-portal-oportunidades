"""Converte em Markdown o edital (PDF) de cada chamada do catálogo (Fomenta360).

Uso:
    python scripts/editais_markdown.py \
        --catalogo public/data/funding-opportunities-v2.json \
        --saida public/data/editais --max 30

Para cada chamada aberta (ou de situação desconhecida) com um PDF de edital
(do catálogo ou, na falta, achado na página oficial da chamada):
- baixa o PDF para a memória, calcula o SHA-256 e, se o hash é novo, converte
  com o Docling (texto + tabelas + OCR nas páginas que são imagem);
- grava `<saida>/<id>.md` (com cabeçalho YAML) e atualiza `<saida>/indice.json`;
- tira do Markdown o prazo de submissão, quando o catálogo não tem prazo;
- descarta o PDF. Nenhum PDF é gravado em disco nem publicado.

Chamada sem PDF cujo edital é a própria página (FAPESP, Serrapilheira, Funbio)
vira Markdown a partir do texto principal da página (`formato: html` no índice).

Markdown de chamada que saiu do catálogo é apagado. Cada execução converte no
máximo `--max` editais (os de prazo mais próximo primeiro); o resto fica para a
próxima.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import signal
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from funding_intelligence.adapters.base import BaseAdapter, erro_passageiro
from funding_intelligence.adapters.generico import extrair_prazo
from funding_intelligence.edital_na_pagina import destino_meta_refresh, escolher_pdf, links_de_pdf, texto_da_pagina

EDITAL = re.compile(r"\b(edital|chamada|regulamento|carta[\s-]convite)\b", re.I)
NAO_EDITAL = re.compile(r"faq|manual|tutorial|resultado|plataforma|anexo|aviso|cadastro|formul[aá]rio|errata", re.I)
PDF = re.compile(r"\.pdf(?:$|[?#/])", re.I)
LIMITE_BYTES = 40 * 1024 * 1024


class Baixador(BaseAdapter):
    """Só para reaproveitar o cliente HTTP do coletor (User-Agent, retentativa)."""

    id = name = url = "editais-markdown"

    def collect(self):  # pragma: no cover - não é uma fonte
        return []


def url_segura(url: str) -> str:
    """Endereço só em ASCII: "Edital_Nº_25.pdf" vira "Edital_N%C2%BA_25.pdf".

    O urllib não codifica sozinho e levantava UnicodeEncodeError (editais da
    FAPERJ). O que já vem codificado (%20) fica como está.
    """
    partes = urllib.parse.urlsplit(url)
    caminho = urllib.parse.quote(partes.path, safe="/%:@!$&'()*+,;=-._~")
    consulta = urllib.parse.quote(partes.query, safe="=&%/:+,;-._~")
    return urllib.parse.urlunsplit((partes.scheme, partes.netloc.encode("idna").decode("ascii"), caminho, consulta, partes.fragment))


class HostsFora:
    """Site que derrubou a conexão nesta execução não é tentado de novo.

    Cada tentativa num site fora do ar custa minutos (timeout de 45 s mais as
    retentativas do cliente); com cinco editais do CNPq, a etapa estourava o
    tempo do job antes de publicar.
    """

    def __init__(self) -> None:
        self._fora: set[str] = set()

    @staticmethod
    def _host(url: str) -> str:
        return urllib.parse.urlsplit(url).netloc.lower()

    def fora(self, url: str) -> bool:
        return self._host(url) in self._fora

    def registrar(self, url: str, erro: BaseException) -> None:
        if erro_passageiro(erro):
            self._fora.add(self._host(url))


class Orcamento:
    """Tempo para começar conversões novas; o que passar disso fica para amanhã.

    `reserva_minutos` é o teto de um edital: só começa um se ele couber inteiro
    no que sobra. Sem isso, um PDF pesado começado aos 34 min estourava o passo.
    """

    def __init__(self, minutos: float, relogio: Callable[[], float] = time.monotonic, reserva_minutos: float = 0) -> None:
        self._relogio = relogio
        self._limite = (minutos - reserva_minutos) * 60
        self._inicio = relogio()

    def esgotado(self) -> bool:
        return self._relogio() - self._inicio >= self._limite


class TempoDoEditalEsgotado(TimeoutError):
    pass


@contextlib.contextmanager
def tempo_maximo(segundos: int):
    """Interrompe a conversão de um edital que passa do teto (SIGALRM, só no Linux/macOS)."""
    if segundos <= 0 or not hasattr(signal, "SIGALRM"):
        yield
        return

    def estourou(_sinal, _quadro):
        raise TempoDoEditalEsgotado(f"conversão passou de {segundos // 60} min")

    anterior = signal.signal(signal.SIGALRM, estourou)
    signal.alarm(segundos)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, anterior)


def pdf_do_edital(op: dict) -> dict | None:
    """O documento que é o edital vigente: PDF com cara de edital, o mais recente."""
    candidatos = [
        (i, d) for i, d in enumerate(op.get("documents") or [])
        if PDF.search(d.get("url") or "") and EDITAL.search(d.get("title") or "") and not NAO_EDITAL.search(d.get("title") or "")
    ]
    if not candidatos:
        # Sem rótulo claro: o primeiro PDF que não é manual/resultado.
        candidatos = [
            (i, d) for i, d in enumerate(op.get("documents") or [])
            if PDF.search(d.get("url") or "") and not NAO_EDITAL.search(d.get("title") or "")
        ][:1]
    if not candidatos:
        return None
    candidatos.sort(key=lambda par: (par[1].get("published") or "", -par[0]), reverse=True)
    return candidatos[0][1]


# Fontes cuja página da chamada não leva ao edital (portal em JavaScript, catálogo
# internacional): buscar nelas só gastaria o tempo da etapa.
SEM_BUSCA_NA_PAGINA = {"eu-horizon"}


def pagina_html(baixador: BaseAdapter, url: str) -> tuple[str, str]:
    """(endereço final, HTML), seguindo um redirecionamento por <meta refresh>."""
    html = baixador.request_bytes(url_segura(url)).decode("utf-8", errors="replace")
    destino = destino_meta_refresh(html, url)
    if destino and destino != url:
        url, html = destino, baixador.request_bytes(url_segura(destino)).decode("utf-8", errors="replace")
    return url, html


def buscar_na_pagina(op: dict, baixador: BaseAdapter, compartilhadas: set[str]) -> tuple[str, dict] | None:
    """O edital achado na página oficial da chamada.

    ("pdf", documento) quando a página tem o link do edital; ("html", {"url",
    "markdown"}) quando o texto da página é o edital; None quando não há um claro.
    Página que serve a mais de uma chamada (listagem) só entrega PDF que cite o
    número do edital, nunca o próprio texto.
    """
    url = (op.get("source") or {}).get("url") or ""
    if not url.startswith(("http://", "https://")):
        return None
    final, html = pagina_html(baixador, url)
    link = escolher_pdf(op.get("title") or "", links_de_pdf(html, final), pagina_compartilhada=url in compartilhadas)
    if link:
        return "pdf", {"title": link.texto or "Edital", "url": link.url}
    if url in compartilhadas:
        return None
    markdown = texto_da_pagina(html)
    return ("html", {"url": final, "markdown": markdown}) if markdown else None


def nome_arquivo(op_id: str) -> str:
    seguro = re.sub(r"[^a-z0-9-]+", "-", op_id.lower()).strip("-")
    return (seguro[:120] or hashlib.sha1(op_id.encode()).hexdigest()) + ".md"


def cabecalho(op: dict, doc: dict, conv, agora: str) -> str:
    campos = {
        "id": op["id"],
        "titulo": op.get("title"),
        "fonte": op["source"]["id"],
        "pagina_oficial": op["source"]["url"],
        "pdf_oficial": doc["url"],
        "pdf_sha256": conv.sha256,
        "paginas": conv.paginas,
        "paginas_com_ocr": conv.paginas_imagem,
        "convertido_em": agora,
        "conversor": conv.conversor,
    }
    linhas = ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in campos.items()] + ["---", ""]
    return "\n".join(linhas)


def prazo_do_texto(markdown: str) -> str | None:
    prazo = extrair_prazo(markdown)
    return prazo if prazo and prazo >= "2000-01-01" else None


def recalcular_prazos(indice: dict, saida: Path) -> int:
    """Relê o prazo dos editais já convertidos. Devolve quantos mudaram.

    O PDF não é convertido de novo, então sem isto uma correção na leitura de
    prazos só valeria para edital novo, e o prazo errado ficaria no índice.
    """
    mudaram = 0
    for entrada in indice.values():
        caminho = saida / entrada["arquivo"]
        if not caminho.exists():
            continue
        texto = caminho.read_text(encoding="utf-8")
        corpo = texto.split("\n---\n", 1)[1] if texto.startswith("---\n") and "\n---\n" in texto else texto
        prazo = prazo_do_texto(corpo)
        if prazo != entrada.get("prazo_no_edital"):
            entrada["prazo_no_edital"] = prazo
            mudaram += 1
    return mudaram


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalogo", default="public/data/funding-opportunities-v2.json")
    ap.add_argument("--saida", default="public/data/editais")
    ap.add_argument("--max", type=int, default=30)
    ap.add_argument("--limite-minutos", type=float, default=35,
                    help="para de começar conversões depois disso, para sobrar tempo de publicar")
    ap.add_argument("--max-minutos-por-edital", type=float, default=8,
                    help="teto de um edital; o que passar é interrompido e fica para a próxima execução")
    args = ap.parse_args()
    orcamento = Orcamento(args.limite_minutos, reserva_minutos=args.max_minutos_por_edital)
    hosts_fora = HostsFora()

    from funding_intelligence.markdown_editais import Conversao, converter_pdf  # Docling só aqui

    saida = Path(args.saida)
    saida.mkdir(parents=True, exist_ok=True)
    caminho_indice = saida / "indice.json"
    indice = json.loads(caminho_indice.read_text(encoding="utf-8")) if caminho_indice.exists() else {}

    if mudaram := recalcular_prazos(indice, saida):
        caminho_indice.write_text(json.dumps(indice, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"prazo relido e corrigido em {mudaram} editais já convertidos")

    catalogo = json.loads(Path(args.catalogo).read_text(encoding="utf-8"))
    hoje = datetime.now(timezone.utc).date().isoformat()
    ops = [o for o in catalogo["opportunities"] if o.get("status") in ("open", "unknown")]
    # Prazo mais próximo primeiro; sem prazo por último.
    ops.sort(key=lambda o: ((o.get("dates") or {}).get("deadline") or "9999", o["id"]))

    contagem_paginas: dict[str, int] = {}
    for o in catalogo["opportunities"]:
        u = (o.get("source") or {}).get("url") or ""
        contagem_paginas[u] = contagem_paginas.get(u, 0) + 1
    compartilhadas = {u for u, n in contagem_paginas.items() if n > 1}

    def gravar(op: dict, doc: dict, conv, formato: str, inicio: float) -> None:
        agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        arquivo = nome_arquivo(op["id"])
        (saida / arquivo).write_text(cabecalho(op, doc, conv, agora) + conv.markdown, encoding="utf-8")
        prazo = prazo_do_texto(conv.markdown)
        indice[op["id"]] = {
            "arquivo": arquivo,
            "pdf_oficial": doc["url"],
            "pdf_sha256": conv.sha256,
            "formato": formato,
            "conversor": conv.conversor,
            "paginas": conv.paginas,
            "paginas_com_ocr": conv.paginas_imagem,
            "prazo_no_edital": prazo,
            "convertido_em": agora,
            "segundos": round(time.monotonic() - inicio, 1),
        }
        # Grava o índice a cada edital: execução interrompida (timeout do job)
        # não perde o registro do que já foi convertido.
        caminho_indice.write_text(json.dumps(indice, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"convertido {op['id']} ({formato}, {conv.conversor}): {conv.paginas} pág ({conv.paginas_imagem} com OCR), prazo={prazo}")

    baixador = Baixador()
    convertidos = falhas = mantidos = achados_na_pagina = 0
    for op in ops:
        doc = pdf_do_edital(op)
        atual = indice.get(op["id"])
        if not doc:
            if op.get("channel") != "chamada_publica" or op["source"]["id"] in SEM_BUSCA_NA_PAGINA:
                continue
            if convertidos >= args.max or orcamento.esgotado() or hosts_fora.fora(op["source"].get("url") or ""):
                if atual:
                    mantidos += 1
                continue
            try:
                achado = buscar_na_pagina(op, baixador, compartilhadas)
            except Exception as erro:
                hosts_fora.registrar(op["source"].get("url") or "", erro)
                if atual:
                    mantidos += 1  # página fora do ar hoje: fica o Markdown de ontem
                print(f"::warning::página de {op['id']} não lida: {type(erro).__name__}: {erro}", file=sys.stderr)
                continue
            if not achado:
                continue
            achados_na_pagina += 1
            formato, doc = achado
            if formato == "html":
                inicio = time.monotonic()
                sha = hashlib.sha256(doc["markdown"].encode("utf-8")).hexdigest()
                if atual and atual.get("pdf_sha256") == sha and (saida / atual["arquivo"]).exists():
                    atual["pdf_oficial"] = doc["url"]
                    mantidos += 1
                    continue
                conv = Conversao(markdown=doc["markdown"], sha256=sha, paginas=0, paginas_imagem=0, conversor="html")
                gravar(op, doc, conv, "html", inicio)
                convertidos += 1
                continue
        if atual and atual.get("pdf_oficial") == doc["url"] and (saida / atual["arquivo"]).exists():
            mantidos += 1
            continue  # mesmo link já convertido; o hash é conferido quando o link muda
        if convertidos >= args.max:
            continue
        if orcamento.esgotado():
            print(f"tempo de conversão esgotado ({args.limite_minutos:g} min): o restante fica para a próxima execução")
            break
        if hosts_fora.fora(doc["url"]):
            falhas += 1
            print(f"::warning::edital de {op['id']} pulado: o site caiu antes nesta execução", file=sys.stderr)
            continue
        try:
            pdf = baixador.request_bytes(url_segura(doc["url"]))
            if len(pdf) > LIMITE_BYTES or not pdf.startswith(b"%PDF"):
                raise ValueError(f"não é PDF ou passa de 40 MB ({len(pdf)} bytes)")
            sha = hashlib.sha256(pdf).hexdigest()
            if atual and atual.get("pdf_sha256") == sha and (saida / atual["arquivo"]).exists():
                atual["pdf_oficial"] = doc["url"]
                mantidos += 1
                continue
            inicio = time.monotonic()
            with tempo_maximo(int(args.max_minutos_por_edital * 60)):
                conv = converter_pdf(pdf, nome=doc["url"].rsplit("/", 1)[-1][:80] or "edital.pdf")
            del pdf  # o PDF não sai da memória
            gravar(op, doc, conv, "pdf", inicio)
            convertidos += 1
        except Exception as erro:
            falhas += 1
            hosts_fora.registrar(doc["url"], erro)
            print(f"::warning::edital de {op['id']} não convertido: {type(erro).__name__}: {erro}", file=sys.stderr)

    # Chamada que saiu do catálogo leva junto o seu Markdown.
    no_catalogo = {o["id"] for o in catalogo["opportunities"]}
    for op_id in [k for k in indice if k not in no_catalogo]:
        (saida / indice[op_id]["arquivo"]).unlink(missing_ok=True)
        del indice[op_id]

    caminho_indice.write_text(json.dumps(indice, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"editais em markdown: {convertidos} convertidos, {mantidos} já em dia, {falhas} falhas, "
        f"{achados_na_pagina} achados na página da chamada, {len(indice)} no índice (hoje {hoje})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
