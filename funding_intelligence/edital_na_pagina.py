"""Edital achado na página da chamada, quando o adaptador não trouxe o PDF (Fomenta360).

Vários adaptadores só guardam a página oficial da chamada (FAPESP, FAPT, FAPEMA,
RNP, FAPESQ...). O edital está lá, mas de três jeitos diferentes:

- link direto para o PDF, às vezes embrulhado num visualizador
  (`viewer.php?file=...pdf`, `docs.google.com/viewerng/viewer?url=...pdf`);
- link de download sem extensão (`central.to.gov.br/download/487270`), cujo
  texto é o nome do arquivo ("EDITAL 08.2026 FAPT ... .pdf");
- o próprio texto da página é o edital (FAPESP, Serrapilheira).

A escolha é conservadora: PDF errado vira ficha errada. Quando o título da
chamada tem número ("Edital 08/2026"), o link precisa citar o mesmo número;
página de listagem com vários editais (FAPES) não entrega o edital de outro.
"""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from dataclasses import dataclass

from bs4 import BeautifulSoup

EDITAL = re.compile(r"\b(edital|chamada|chamamento|regulamento|carta[\s-]convite|call)\b", re.I)
NAO_EDITAL = re.compile(
    r"faq|manual|tutorial|resultado|plataforma|anexo|aviso|cadastro|formul[aá]rio|errata|"
    r"pol[ií]tica\s+de\s+privacidade|privacidade|e-?book|modelo|termo\s+de|declara[çc][ãa]o|"
    r"enquadramento|homologa|recurso|ata\b|portaria",
    re.I,
)
RETIFICACAO = re.compile(r"retifica|rerratifica", re.I)
PDF = re.compile(r"\.pdf(?:$|[?#/&])", re.I)
DOWNLOAD = re.compile(r"/download/|/baixar/|/arquivo/|download=|/files?/", re.I)
NUMERO_TITULO = re.compile(r"(?<!\d)0*(\d{1,3})\s*[/.\-_]\s*(20\d{2})(?!\d)")

# Texto mínimo para a página valer como edital em si (abaixo disso é vitrine).
MIN_CARACTERES_PAGINA = 2500


@dataclass(frozen=True)
class LinkPdf:
    texto: str
    url: str


def destino_meta_refresh(html: str, base: str) -> str | None:
    """Página de redirecionamento (`<meta http-equiv="refresh">`), como a da FAPESP."""
    m = re.search(r"""<meta[^>]+http-equiv=["']?refresh["']?[^>]+content=["'][^"']*url=['"]?([^'">]+)""", html, re.I)
    return urllib.parse.urljoin(base, m.group(1).strip()) if m else None


def _desembrulhar(url: str) -> str:
    """`viewer.php?file=X.pdf` e `viewerng/viewer?url=X.pdf` viram X.pdf."""
    partes = urllib.parse.urlsplit(url)
    consulta = urllib.parse.parse_qs(partes.query)
    for chave in ("file", "url", "src"):
        for valor in consulta.get(chave, []):
            if PDF.search(valor):
                return valor
    return url


def links_de_pdf(html: str, base: str) -> list[LinkPdf]:
    """Links da página que levam a um PDF, na ordem em que aparecem."""
    vistos: set[str] = set()
    links: list[LinkPdf] = []
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        url = _desembrulhar(urllib.parse.urljoin(base, a["href"].strip()))
        texto = " ".join(a.get_text(" ", strip=True).split())
        if not url.startswith(("http://", "https://")):
            continue
        e_pdf = PDF.search(url) or (DOWNLOAD.search(url) and PDF.search(texto))
        if not e_pdf or url in vistos:
            continue
        vistos.add(url)
        links.append(LinkPdf(texto=texto, url=url))
    return links


def numero_do_titulo(titulo: str) -> tuple[int, str] | None:
    m = NUMERO_TITULO.search(titulo or "")
    return (int(m.group(1)), m.group(2)) if m else None


def _rotulo(link: LinkPdf) -> str:
    arquivo = urllib.parse.unquote(urllib.parse.urlsplit(link.url).path.rsplit("/", 1)[-1])
    return f"{link.texto} {arquivo}".replace("_", " ")


def _cita_numero(rotulo: str, numero: tuple[int, str]) -> bool:
    n, ano = numero
    return re.search(rf"(?<!\d)0*{n}\s*[/.\-_ ]\s*(?:{ano}|{ano[2:]})(?!\d)", rotulo) is not None


# Palavras que todo título e todo link de edital têm: não identificam a chamada.
_GENERICAS = {
    "edital", "editais", "chamada", "chamadas", "publica", "publico", "chamamento", "programa", "projeto",
    "projetos", "apoio", "selecao", "propostas", "proposta", "pesquisa", "fundacao", "amparo", "estado",
    "conjunta", "para", "com", "das", "dos", "nas", "nos", "pelo", "pela", "2024", "2025", "2026", "2027",
    "regulamento", "arquivo", "baixar", "download", "abrir", "pdf",
}


def _palavras(texto: str) -> set[str]:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return {p for p in re.findall(r"[a-z0-9]{4,}", sem_acento) if p not in _GENERICAS}


def escolher_pdf(titulo: str, links: list[LinkPdf], pagina_compartilhada: bool = False) -> LinkPdf | None:
    """O link que é o edital da chamada, ou None se não houver um claro.

    Em página que lista várias chamadas, título sem número só aceita link que
    cite alguma palavra própria do título: a chamada "Economia Azul" da FAPES
    levava o PDF do Edital 30/2026, o único da listagem.
    """
    numero = numero_do_titulo(titulo)
    proprias = _palavras(titulo)
    melhor: tuple[int, int, LinkPdf] | None = None
    for ordem, link in enumerate(links):
        rotulo = _rotulo(link)
        if NAO_EDITAL.search(rotulo) and not RETIFICACAO.search(rotulo):
            continue
        cita = numero is not None and _cita_numero(rotulo, numero)
        if numero is not None and not cita:
            continue  # título com número: o link tem de ser deste edital
        if not cita and not EDITAL.search(rotulo):
            continue  # sem número no título, o link precisa ter cara de edital
        if pagina_compartilhada and not cita and not (proprias & _palavras(rotulo)):
            continue
        # Retificação é parcial: o edital completo vem antes dela.
        nota = 2 * bool(EDITAL.search(rotulo)) + 4 * cita - 3 * bool(RETIFICACAO.search(rotulo))
        if melhor is None or nota > melhor[0]:
            melhor = (nota, ordem, link)
    return melhor[2] if melhor else None


_DESCARTAR = ("script", "style", "noscript", "nav", "header", "footer", "aside", "form", "iframe", "svg", "button")
_BLOCOS = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ", "li": "- ", "p": "", "tr": "", "dt": "", "dd": ""}


def texto_da_pagina(html: str) -> str | None:
    """Conteúdo principal da página em Markdown simples, ou None se for curto demais.

    Só o miolo (`main`, `article` ou `.entry-content`): menu, rodapé e barra
    lateral mudam todo dia e fariam o hash do edital mudar sem o edital mudar.
    """
    sopa = BeautifulSoup(html, "html.parser")
    raiz = (
        sopa.select_one("article .entry-content, .entry-content, article")
        or sopa.find("main")
        or sopa.body
    )
    if raiz is None:
        return None
    for lixo in raiz.find_all(_DESCARTAR):
        lixo.decompose()
    linhas: list[str] = []
    for no in raiz.find_all(list(_BLOCOS)):
        if no.find(list(_BLOCOS)):
            continue  # bloco que contém outro bloco: o texto sai pelo de dentro
        if no.name == "tr":
            celulas = [" ".join(c.get_text(" ", strip=True).split()) for c in no.find_all(["td", "th"])]
            texto = " | ".join(c for c in celulas if c)
        else:
            texto = " ".join(no.get_text(" ", strip=True).split())
        if texto:
            linhas.append(_BLOCOS[no.name] + texto)
    markdown = "\n\n".join(linhas).strip()
    return markdown + "\n" if len(markdown) >= MIN_CARACTERES_PAGINA else None
