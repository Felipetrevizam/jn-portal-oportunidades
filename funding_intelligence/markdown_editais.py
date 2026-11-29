"""Edital em PDF -> Markdown (Fomenta360).

Regra do projeto: o PDF do edital não é guardado em lugar nenhum. Ele é baixado
para a memória, convertido em Markdown e descartado; fica o Markdown, o link
oficial do PDF e o hash SHA-256 do arquivo (para saber quando o órgão trocou o
documento, sem precisar guardá-lo).

A conversão usa o Docling (docling-project/docling, MIT): lê a camada de texto
quando ela existe, reconhece tabelas (cronogramas, valores) e aplica OCR às
páginas que são só imagem (edital escaneado), com o EasyOCR em português.

O OCR só liga quando o PDF tem página sem camada de texto. Ligado sempre, o
EasyOCR passava por todas as páginas na CPU do runner: um edital de 53 páginas
levava 7 minutos, e EMBRAPII, FAPESC e FAPES estouravam o teto de 8 minutos todo
dia (28/11/2026), gastando 24 dos 40 minutos da etapa sem converter nada.

Se o Docling falhar (ou passar do tempo) e o PDF tiver texto, o Markdown sai da
camada de texto pelo pypdf: sem tabelas bem montadas, mas com o texto inteiro,
que é o que a ficha de requisitos precisa.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from pypdf import PdfReader

# Página com menos texto que isto na camada de texto é tratada como imagem.
MIN_CARACTERES_PAGINA = 40


@dataclass
class Conversao:
    markdown: str
    sha256: str
    paginas: int
    paginas_imagem: int  # páginas sem camada de texto (passaram por OCR)
    conversor: str = "docling"  # "docling" ou "pypdf" (plano B)


def paginas_sem_texto(pdf: bytes) -> tuple[int, int]:
    """(total de páginas, páginas sem camada de texto)."""
    try:
        leitor = PdfReader(io.BytesIO(pdf))
    except Exception:
        return 0, 0
    total = len(leitor.pages)
    vazias = 0
    for pagina in leitor.pages:
        try:
            texto = pagina.extract_text() or ""
        except Exception:
            texto = ""
        if len(texto.strip()) < MIN_CARACTERES_PAGINA:
            vazias += 1
    return total, vazias


_conversores: dict[bool, object] = {}


def _docling(com_ocr: bool):
    """Conversor criado uma vez por processo e por modo (carrega os modelos de layout e OCR)."""
    if com_ocr not in _conversores:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import EasyOcrOptions, PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        opcoes = PdfPipelineOptions(
            do_ocr=com_ocr,
            do_table_structure=True,
            ocr_options=EasyOcrOptions(lang=["pt", "en"]),
        )
        _conversores[com_ocr] = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opcoes)})
    return _conversores[com_ocr]


def texto_pypdf(pdf: bytes) -> str:
    """Camada de texto do PDF, página a página (plano B quando o Docling falha)."""
    leitor = PdfReader(io.BytesIO(pdf))
    paginas = []
    for numero, pagina in enumerate(leitor.pages, start=1):
        try:
            texto = (pagina.extract_text() or "").strip()
        except Exception:
            texto = ""
        if texto:
            paginas.append(f"<!-- página {numero} -->\n\n{texto}")
    return "\n\n".join(paginas)


def converter_pdf(pdf: bytes, nome: str = "edital.pdf") -> Conversao:
    """Converte o PDF (em memória) em Markdown. Nada é escrito em disco."""
    total, vazias = paginas_sem_texto(pdf)
    sha = hashlib.sha256(pdf).hexdigest()
    try:
        from docling.datamodel.base_models import DocumentStream

        resultado = _docling(com_ocr=vazias > 0).convert(DocumentStream(name=nome, stream=io.BytesIO(pdf)))
        markdown = resultado.document.export_to_markdown()
        conversor = "docling"
    except Exception:
        # Sem camada de texto não há plano B: o erro sobe e o edital fica para amanhã.
        if total == 0 or vazias == total:
            raise
        markdown = texto_pypdf(pdf)
        conversor = "pypdf"
    return Conversao(
        markdown=markdown.strip() + "\n",
        sha256=sha,
        paginas=total,
        paginas_imagem=vazias,
        conversor=conversor,
    )
