"""Leitura mínima de planilha .xlsx (só a primeira aba), sem dependência nova.

Existe para páginas de órgão que publicam a lista de editais como planilha e
montam a tabela no navegador (FAPEG, desde dezembro de 2026): a planilha é
pública e está no próprio HTML, então basta lê-la.
"""

from __future__ import annotations

import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
PACOTE = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
# Teto por arquivo interno já descompactado: planilha de órgão tem dezenas de KB.
LIMITE = 20 * 1024 * 1024


def ler_primeira_aba(conteudo: bytes) -> list[dict[str, tuple[str, str | None]]]:
    """Linhas da primeira aba: {cabeçalho: (texto, link da célula)}. A linha 1 é o cabeçalho."""
    with zipfile.ZipFile(io.BytesIO(conteudo)) as arquivo:
        nomes = set(arquivo.namelist())

        def xml(nome: str) -> ET.Element | None:
            if nome not in nomes:
                return None
            if arquivo.getinfo(nome).file_size > LIMITE:
                raise ValueError(f"planilha grande demais: {nome}")
            return ET.fromstring(arquivo.read(nome))

        def relacoes(nome: str) -> dict[str, str]:
            pasta, base = posixpath.split(nome)
            raiz = xml(f"{pasta}/_rels/{base}.rels")
            return {r.get("Id", ""): r.get("Target", "") for r in raiz.iter(PACOTE)} if raiz is not None else {}

        livro = xml("xl/workbook.xml")
        primeira = livro.find(f"{NS}sheets/{NS}sheet") if livro is not None else None
        if primeira is None:
            raise ValueError("planilha sem abas")
        alvo = relacoes("xl/workbook.xml").get(primeira.get(REL, ""), "")
        caminho = alvo.lstrip("/") if alvo.startswith("/") else posixpath.normpath(f"xl/{alvo}")
        aba = xml(caminho)
        if aba is None:
            raise ValueError("primeira aba não encontrada na planilha")

        compartilhados = xml("xl/sharedStrings.xml")
        textos = [_texto(si) for si in compartilhados.iter(f"{NS}si")] if compartilhados is not None else []
        destinos = relacoes(caminho)
        links = {h.get("ref", ""): destinos.get(h.get(REL, "")) for h in aba.iter(f"{NS}hyperlink")}

    linhas: list[dict[str, tuple[str, str | None]]] = []
    cabecalho: dict[str, str] = {}
    for linha in aba.iter(f"{NS}row"):
        celulas: dict[str, tuple[str, str | None]] = {}
        for c in linha.iter(f"{NS}c"):
            ref = c.get("r", "")
            valor = c.findtext(f"{NS}v") or ""
            if c.get("t") == "s" and valor:
                valor = textos[int(valor)]
            elif c.get("t") == "inlineStr":
                valor = _texto(c)
            valor = " ".join(valor.split())
            if valor:
                celulas[re.sub(r"\d", "", ref)] = (valor, links.get(ref))
        if not cabecalho:
            cabecalho = {coluna: texto for coluna, (texto, _) in celulas.items()}
        elif celulas:
            linhas.append({cabecalho[k]: v for k, v in celulas.items() if k in cabecalho})
    return linhas


def _texto(no: ET.Element) -> str:
    return "".join(t.text or "" for t in no.iter(f"{NS}t"))
