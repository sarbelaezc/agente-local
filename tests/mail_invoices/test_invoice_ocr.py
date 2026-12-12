from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image, ImageDraw, ImageFont

from mail_invoices.documents import DocumentError, parse_document
from shared.local_model import validate_local_url
from mail_invoices.ocr import TesseractOcr

TESSERACT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
# The English data Tesseract installs reads this ASCII text; the Spanish data in the
# local data folder is never read by a test.
TESSDATA = TESSERACT.parent / "tessdata"
FONT = Path(r"C:\Windows\Fonts\arial.ttf")


def _scanned_pdf(lines):
    image = Image.new("L", (1700, 900), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(FONT), 44) if FONT.exists() else ImageFont.load_default()
    for index, line in enumerate(lines):
        draw.text((80, 80 + index * 90), line, fill=0, font=font)
    stream = BytesIO()
    image.save(stream, format="PDF", resolution=150)
    return stream.getvalue()


PDF_LINES = [
    "Factura No. OCR-2024-58",
    "Fecha de expedicion: 15/03/2024",
    "Total a pagar: COP $250.000",
]


class FakeOcr:
    def pdf_text(self, data):
        return "\n".join(PDF_LINES)


def test_scanned_pdf_without_ocr_requires_manual_review():
    with pytest.raises(DocumentError, match="revisión manual"):
        parse_document(_scanned_pdf(PDF_LINES), "scan.pdf")


def test_scanned_pdf_uses_ocr_text_and_requires_review():
    candidate = parse_document(_scanned_pdf(PDF_LINES), "scan.pdf", FakeOcr())[0]
    assert candidate.method == "ocr"
    assert candidate.number == "OCR-2024-58"
    assert candidate.issued == date(2024, 3, 15)
    assert candidate.amount == Decimal("250000")
    assert candidate.requires_review


def test_missing_tesseract_fails_safely(tmp_path):
    ocr = TesseractOcr(tmp_path / "missing.exe")
    with pytest.raises(DocumentError, match="No se encontró"):
        parse_document(_scanned_pdf(PDF_LINES), "scan.pdf", ocr)


def test_ocr_languages_are_validated():
    with pytest.raises(ValueError):
        TesseractOcr(TESSERACT, languages="spa; del")


@pytest.mark.parametrize("url", ["http://10.0.0.5:11434", "https://127.0.0.1:11434"])
def test_remote_ollama_urls_are_rejected(url):
    with pytest.raises(ValueError):
        validate_local_url(url)


@pytest.mark.skipif(
    not TESSERACT.is_file() or not (TESSDATA / "eng.traineddata").is_file(),
    reason="Local Tesseract with English data is not installed",
)
def test_real_tesseract_reads_a_scanned_invoice():
    ocr = TesseractOcr(TESSERACT, TESSDATA, "eng")
    candidate = parse_document(_scanned_pdf(PDF_LINES), "scan.pdf", ocr)[0]
    assert candidate.method == "ocr"
    assert candidate.number == "OCR-2024-58"
    assert candidate.issued == date(2024, 3, 15)
    assert candidate.amount == Decimal("250000")


def test_a_page_that_cannot_be_rendered_needs_manual_review(monkeypatch):
    import pypdfium2 as pdfium

    from mail_invoices import ocr

    class Page:
        def get_size(self):
            return 100, 100

        def render(self, **options):
            raise pdfium.PdfiumError("dañada")

        def close(self):
            pass

    class Document:
        def __len__(self):
            return 1

        def __getitem__(self, index):
            return Page()

        def close(self):
            pass

    monkeypatch.setattr(ocr.pdfium, "PdfDocument", lambda data: Document())
    with pytest.raises(DocumentError, match="No se puede renderizar"):
        ocr.render_pdf_pages(b"%PDF")


def test_the_scans_of_one_message_share_its_ocr_time(tmp_path, monkeypatch):
    import subprocess

    from mail_invoices import ocr
    from mail_invoices.classification import review_items

    clock, timeouts = [0.0], []

    def run(*args, timeout, **kwargs):
        timeouts.append(timeout)
        clock[0] += min(timeout, 50)
        if timeout < 50:
            raise subprocess.TimeoutExpired("tesseract", timeout)
        return subprocess.CompletedProcess(args, 0, "\n".join(PDF_LINES).encode(), b"")

    monkeypatch.setattr(ocr.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ocr.subprocess, "run", run)
    monkeypatch.setattr(ocr, "rendered_pages", lambda data, pages, seconds: [b"png"])
    monkeypatch.setattr(ocr, "MESSAGE_SECONDS", 120.0)
    executable = tmp_path / "tesseract.exe"
    executable.write_bytes(b"")
    engine = TesseractOcr(executable)
    with ZipFile(tmp_path / "scans.zip", "w") as archive:
        for index in range(4):
            archive.writestr(f"{index}.pdf", _scanned_pdf([str(index)]))

    for _ in range(2):  # the second message gets its own time
        timeouts.clear()
        errors: list[str] = []
        items = review_items([tmp_path / "scans.zip"], "Facturas", engine, None, errors, [])
        assert items and timeouts == [60.0, 60.0, 20.0]
        assert len(errors) == 2 and "tardó demasiado" in errors[0] and "agotó su tiempo" in errors[1]


def test_ocr_limits_and_tesseract_failures_need_manual_review(tmp_path, monkeypatch):
    import subprocess

    from mail_invoices import ocr

    with pytest.raises(DocumentError, match="No se puede renderizar"):
        ocr.render_pdf_pages(b"no es un pdf")
    pages = _scanned_pdf(["x"])
    with pytest.raises(DocumentError, match="límite de 0 páginas del OCR"):
        ocr.render_pdf_pages(pages, max_pages=0)
    monkeypatch.setattr(ocr, "MAX_PAGE_PIXELS", 10)
    with pytest.raises(DocumentError, match="demasiado grande"):
        ocr.render_pdf_pages(pages)
    monkeypatch.undo()

    executable = tmp_path / "tesseract.exe"
    executable.write_bytes(b"")
    engine = TesseractOcr(executable)
    assert "--tessdata-dir" not in engine._command()

    def answer(returncode=0, stdout=b"", error=None):
        def run(*args, **kwargs):
            if error:
                raise error
            return subprocess.CompletedProcess(args, returncode, stdout, b"")
        return run

    for run, message in (
        (answer(error=subprocess.TimeoutExpired("tesseract", 1)), "tardó demasiado"),
        (answer(error=OSError("bloqueado")), "No se pudo iniciar Tesseract"),
        (answer(returncode=1), "Tesseract falló"),
    ):
        monkeypatch.setattr(ocr.subprocess, "run", run)
        with pytest.raises(DocumentError, match=message):
            engine.image_text(b"png")
    monkeypatch.setattr(ocr.subprocess, "run", answer(stdout=b"x" * 70000))
    monkeypatch.setattr(ocr, "rendered_pages", lambda data, pages, seconds: [b"png"])
    with pytest.raises(DocumentError, match="texto del OCR supera el límite"):
        engine.pdf_text(b"%PDF")


def test_a_page_that_never_ends_rendering_is_stopped_and_needs_manual_review(tmp_path):
    import time

    from tests.hostile_pdf import endless_pdf

    executable = tmp_path / "tesseract.exe"
    executable.write_bytes(b"")
    started = time.monotonic()
    with pytest.raises(DocumentError, match="tardó demasiado"):
        TesseractOcr(executable, timeout_seconds=3).pdf_text(endless_pdf())
    assert time.monotonic() - started < 20


def test_pages_are_rendered_in_another_process(monkeypatch, capsys):
    import json
    import subprocess
    from types import SimpleNamespace

    from mail_invoices import ocr

    [page] = ocr.rendered_pages(_scanned_pdf(["x"]), 5, 60)
    assert page.startswith(b"\x89PNG")
    with pytest.raises(DocumentError, match="límite de 0 páginas del OCR"):
        ocr.rendered_pages(_scanned_pdf(["x"]), 0, 60)

    # What that process runs, read here from its own stdin and stdout.
    for pages, expected in (("5", "pages"), ("0", "error")):
        monkeypatch.setattr(ocr.sys, "argv", ["ocr", pages])
        monkeypatch.setattr(ocr.sys, "stdin", SimpleNamespace(buffer=BytesIO(_scanned_pdf(["x"]))))
        ocr.render_worker()
        assert list(json.loads(capsys.readouterr().out)) == [expected]

    def crashed(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, b"", b"")

    def blocked(*args, **kwargs):
        raise OSError("bloqueado")

    for run in (crashed, blocked):
        monkeypatch.setattr(ocr.subprocess, "run", run)
        with pytest.raises(DocumentError, match="No se puede renderizar"):
            ocr.rendered_pages(b"%PDF", 5, 60)
