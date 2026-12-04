import io
import zipfile

import requests
from .runtime import tessdata_directory
from django.conf import settings


class ProcessingError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def validate_file(data, extension):
    if not data or len(data) > settings.DOCUMENT_MAX_BYTES:
        raise ProcessingError("file_size_invalid")
    if extension == "pdf" and not data.startswith(b"%PDF-"):
        raise ProcessingError("file_signature_invalid")
    if extension == "ppt" and not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        raise ProcessingError("file_signature_invalid")
    if extension in {"docx", "pptx"}:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                entries = z.infolist()
                if (
                    len(entries) > 5000
                    or sum(x.file_size for x in entries)
                    > settings.DOCUMENT_MAX_EXPANDED_BYTES
                    or any(x.flag_bits & 1 for x in entries)
                ):
                    raise ProcessingError("unsafe_archive")
                required = (
                    "word/document.xml"
                    if extension == "docx"
                    else "ppt/presentation.xml"
                )
                if required not in z.namelist() or any(
                    "vbaproject" in x.filename.lower() for x in entries
                ):
                    raise ProcessingError("file_signature_invalid")
        except zipfile.BadZipFile:
            raise ProcessingError("file_signature_invalid") from None
    if extension == "txt":
        try:
            text = data.decode("utf-8-sig")
            if "\x00" in text:
                raise ValueError
        except (UnicodeDecodeError, ValueError):
            raise ProcessingError("text_must_be_utf8") from None


def extract(data, extension):
    pages = []
    if extension == "txt":
        pages = [(1, "", data.decode("utf-8-sig"))]
    elif extension == "pdf":
        import pymupdf

        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or len(pdf) > settings.DOCUMENT_MAX_PAGES:
                raise ProcessingError("pdf_encrypted_or_too_many_pages")
            for number, page in enumerate(pdf, 1):
                text = page.get_text()
                if len(text.strip()) < settings.DOCUMENT_OCR_MIN_CHARS:
                    try:
                        tp = page.get_textpage_ocr(
                            language=settings.OCR_LANGUAGES,
                            dpi=150,
                            full=True,
                        tessdata=tessdata_directory() or None,
                        )
                        text = page.get_text(textpage=tp)
                    except Exception:
                        raise ProcessingError("ocr_unavailable_or_failed") from None
                pages.append((number, "", text))
    elif extension == "docx":
        from docx import Document

        doc = Document(io.BytesIO(data))
        heading = ""
        # DOCX is reflowable: page is a logical section number, not a fabricated printed page.
        section = 1
        for p in doc.paragraphs:
            if p.style and p.style.name.startswith("Heading"):
                heading = p.text[:300]
                section += 1
            if p.text.strip():
                pages.append((section, heading, p.text))
        for table in doc.tables:
            pages.append(
                (
                    section,
                    heading,
                    "\n".join(" | ".join(c.text for c in r.cells) for r in table.rows),
                )
            )
    elif extension == "pptx":
        from pptx import Presentation

        presentation = Presentation(io.BytesIO(data))
        for number, slide in enumerate(presentation.slides, 1):
            text = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    text.append(shape.text)
                if shape.has_table:
                    text.extend(
                        " | ".join(c.text for c in r.cells) for r in shape.table.rows
                    )
            pages.append(
                (
                    number,
                    slide.shapes.title.text[:300] if slide.shapes.title else "",
                    "\n".join(text),
                )
            )
    elif extension == "ppt":
        if not settings.TIKA_URL:
            raise ProcessingError("legacy_ppt_parser_not_configured")
        response = requests.put(
            settings.TIKA_URL.rstrip("/") + "/tika",
            data=data,
            headers={
                "Accept": "text/plain",
                "Content-Type": "application/vnd.ms-powerpoint",
            },
            timeout=(5, settings.DOCUMENT_PARSE_TIMEOUT),
            stream=True,
        )
        response.raise_for_status()
        with response:
            parts = []
            length = 0
            for part in response.iter_content(65536):
                length += len(part)
                if length > settings.DOCUMENT_MAX_TEXT_CHARS * 4:
                    raise ProcessingError("extracted_text_too_large")
                parts.append(part)
        pages = [(1, "", b"".join(parts).decode("utf-8"))]
    if (
        len(pages) > settings.DOCUMENT_MAX_PAGES
        or sum(len(p[2]) for p in pages) > settings.DOCUMENT_MAX_TEXT_CHARS
    ):
        raise ProcessingError("document_extraction_limit")
    if not any(p[2].strip() for p in pages):
        raise ProcessingError("no_extractable_text")
    return pages


def chunk_pages(pages):
    size = settings.DOCUMENT_CHUNK_CHARS
    overlap = settings.DOCUMENT_CHUNK_OVERLAP
    chunks = []
    for page, heading, text in pages:
        text = text.replace("\x00", "").strip()
        for start in range(0, len(text), size - overlap):
            part = text[start : start + size].strip()
            if part:
                chunks.append(
                    {
                        "position": len(chunks),
                        "page": page,
                        "heading": heading,
                        "text": part,
                    }
                )
    if len(chunks) > settings.DOCUMENT_MAX_CHUNKS:
        raise ProcessingError("too_many_chunks")
    return chunks
