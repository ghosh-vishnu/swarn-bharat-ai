import io
import zipfile
from types import SimpleNamespace

import pytest

from documents.embeddings import embed
from documents.parsers import ProcessingError, chunk_pages, extract, validate_file


def test_txt_and_bounded_chunks(settings):
    settings.DOCUMENT_CHUNK_CHARS = 10
    settings.DOCUMENT_CHUNK_OVERLAP = 2
    validate_file(b"AI learning text", "txt")
    pages = extract(b"AI learning text", "txt")
    chunks = chunk_pages(pages)
    assert chunks[0]["page"] == 1 and chunks[0]["text"] == "AI learnin"
    assert chunks[1]["position"] == 1 and chunks[1]["text"].startswith("ing")


@pytest.mark.parametrize(
    "data,extension",
    [
        (b"not a pdf", "pdf"),
        (b"not a zip", "docx"),
        (b"not a ppt", "ppt"),
        (b"\x00binary", "txt"),
        (b"\xff", "txt"),
    ],
)
def test_invalid_signatures(data, extension):
    with pytest.raises(ProcessingError):
        validate_file(data, extension)


def test_office_archive_limits(settings):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("word/document.xml", "x" * 1000)
    settings.DOCUMENT_MAX_EXPANDED_BYTES = 100
    with pytest.raises(ProcessingError, match="unsafe_archive"):
        validate_file(data.getvalue(), "docx")


def test_docx_and_pptx_extraction():
    from docx import Document
    from pptx import Presentation

    doc = Document()
    doc.add_heading("Embeddings", level=1)
    doc.add_paragraph("Vectors represent inputs.")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Term"
    table.cell(0, 1).text = "Meaning"
    file = io.BytesIO()
    doc.save(file)
    pages = extract(file.getvalue(), "docx")
    assert any("Vectors" in p[2] for p in pages) and any("Term" in p[2] for p in pages)
    slides = Presentation()
    slide = slides.slides.add_slide(slides.slide_layouts[1])
    slide.shapes.title.text = "Title"
    slide.placeholders[1].text = "AI content"
    file = io.BytesIO()
    slides.save(file)
    assert extract(file.getvalue(), "pptx")[0] == (1, "Title", "Title\nAI content")


def test_pdf_native_text_and_ocr_failure(monkeypatch):
    import pymupdf

    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text(
        (30, 30), "Artificial intelligence learning material with native text."
    )
    data = pdf.tobytes()
    pdf.close()
    assert "Artificial" in extract(data, "pdf")[0][2]
    blank = pymupdf.open()
    blank.new_page()
    data = blank.tobytes()
    blank.close()

    def unavailable(*args, **kwargs):
        raise RuntimeError("not installed")

    monkeypatch.setattr(pymupdf.Page, "get_textpage_ocr", unavailable)
    with pytest.raises(ProcessingError, match="ocr_unavailable"):
        extract(data, "pdf")


def test_embedding_configuration_dimensions_and_finite_validation(
    settings, monkeypatch
):
    settings.EMBEDDING_MODEL = "configured-embedding"
    settings.EMBEDDING_DIMENSIONS = 3
    settings.EMBEDDING_API_KEY = "test-only"
    settings.EMBEDDING_API_URL = "https://example.invalid/embeddings"
    payload = {"data": [{"index": 0, "embedding": [1, 0, 0]}]}
    monkeypatch.setattr(
        "documents.embeddings.requests.post",
        lambda *a, **k: SimpleNamespace(
            raise_for_status=lambda: None, json=lambda: payload
        ),
    )
    assert embed(["text"]) == [[1, 0, 0]]
    payload["data"][0]["embedding"] = [float("nan"), 0, 0]
    with pytest.raises(ProcessingError, match="invalid_embedding_vector"):
        embed(["text"])
    with pytest.raises(ProcessingError, match="embedding_model_changed"):
        embed(["text"], expected_model="old", expected_dimensions=3)


def test_production_scan_cannot_use_development_bypass(settings):
    from documents.tasks import scan

    settings.DEBUG = False
    settings.DOCUMENT_SCAN_BACKEND = "development"
    with pytest.raises(ProcessingError, match="malware_scanner_not_configured"):
        scan(b"file")


def test_clamav_found_result_rejects_upload(settings, monkeypatch):
    from documents.tasks import scan

    settings.DOCUMENT_SCAN_BACKEND = "clamav"

    class Scanner:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def settimeout(self, value):
            pass

        def sendall(self, data):
            pass

        def recv(self, size):
            return b"stream: test-virus FOUND\0"

    monkeypatch.setattr(
        "documents.tasks.socket.create_connection", lambda *a, **k: Scanner()
    )
    with pytest.raises(ProcessingError, match="malware_detected"):
        scan(b"file")
