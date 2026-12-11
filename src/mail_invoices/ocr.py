from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import pypdfium2 as pdfium

from mail_invoices.documents import MAX_PDF_TEXT, DocumentError

MAX_OCR_PAGES = 5
MAX_PAGE_PIXELS = 40_000_000
RENDER_SCALE = 300 / 72
MESSAGE_SECONDS = 300.0  # OCR time of all the attachments of one message


def render_pdf_pages(
    data: bytes, max_pages: int = MAX_OCR_PAGES, scale: float = RENDER_SCALE
) -> list[bytes]:
    """Render PDF pages to grayscale PNG bytes in memory, without writing files."""
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise DocumentError("No se puede renderizar el PDF escaneado para el OCR") from exc
    images = []
    try:
        if len(pdf) > max_pages:
            raise DocumentError(f"El PDF escaneado supera el límite de {max_pages} páginas del OCR")
        for index in range(len(pdf)):
            page = pdf[index]
            try:
                width, height = page.get_size()
                if width * scale * height * scale > MAX_PAGE_PIXELS:
                    raise DocumentError("Una página del PDF escaneado es demasiado grande para el OCR")
                # pypdfium2 supports fractional scaling but infers int from its default.
                try:
                    image = page.render(scale=scale, grayscale=True).to_pil()  # pyright: ignore[reportArgumentType]
                except pdfium.PdfiumError as exc:
                    raise DocumentError("No se puede renderizar una página del PDF escaneado para el OCR") from exc
                buffer = BytesIO()
                image.save(buffer, format="PNG")
                images.append(buffer.getvalue())
            finally:
                page.close()
    finally:
        pdf.close()
    return images


def rendered_pages(data: bytes, max_pages: int, seconds: float) -> list[bytes]:
    """render_pdf_pages in another process: pdfium cannot be interrupted, only killed."""
    try:
        completed = subprocess.run(
            [sys.executable, "-P", "-m", "mail_invoices.ocr", str(max_pages)],
            input=data, capture_output=True, timeout=max(0.0, seconds), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DocumentError("El PDF escaneado tardó demasiado en convertirse; requiere revisión manual") from exc
    except OSError as exc:
        raise DocumentError("No se puede renderizar el PDF escaneado para el OCR") from exc
    if completed.returncode != 0:
        raise DocumentError("No se puede renderizar el PDF escaneado para el OCR")
    answer = json.loads(completed.stdout)
    if "error" in answer:
        raise DocumentError(answer["error"])
    return [base64.b64decode(page) for page in answer["pages"]]


def render_worker() -> None:
    """The other process: a PDF on stdin, its pages or the reason it has none on stdout."""
    try:
        pages = render_pdf_pages(sys.stdin.buffer.read(), int(sys.argv[1]))
        answer: dict = {"pages": [base64.b64encode(page).decode("ascii") for page in pages]}
    except DocumentError as exc:
        answer = {"error": str(exc)}
    print(json.dumps(answer))


class TesseractOcr:
    """Local OCR through the Tesseract CLI; images are passed through stdin."""

    def __init__(
        self,
        executable: Path,
        tessdata_dir: Path | None = None,
        languages: str = "spa+eng",
        timeout_seconds: float = 60.0,
        max_pages: int = MAX_OCR_PAGES,
    ) -> None:
        if not re.fullmatch(r"[a-z_]+(?:\+[a-z_]+)*", languages):
            raise ValueError("Los idiomas del OCR deben tener la forma 'spa+eng'")
        self._executable = executable
        self._tessdata_dir = tessdata_dir
        self._languages = languages
        self._timeout = timeout_seconds
        self._max_pages = max_pages
        self.start_message()

    def start_message(self) -> None:
        """Give the next message its own OCR time, so one full of scans cannot hold the batch."""
        self._left = MESSAGE_SECONDS

    def _command(self) -> list[str]:
        command = [str(self._executable), "stdin", "stdout", "-l", self._languages]
        if self._tessdata_dir is not None:
            command += ["--tessdata-dir", str(self._tessdata_dir)]
        return command + ["--psm", "3"]

    def image_text(self, png: bytes, seconds: float = MESSAGE_SECONDS) -> str:
        if not self._executable.is_file():
            raise DocumentError("No se encontró Tesseract; el PDF escaneado requiere revisión manual")
        try:
            completed = subprocess.run(
                self._command(), input=png, capture_output=True,
                timeout=max(0.0, min(self._timeout, seconds)), check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise DocumentError("El OCR tardó demasiado; el PDF escaneado requiere revisión manual") from exc
        except OSError as exc:
            raise DocumentError("No se pudo iniciar Tesseract") from exc
        if completed.returncode != 0:
            raise DocumentError("Tesseract falló; revisa los idiomas del OCR y tessdata_dir")
        return completed.stdout.decode("utf-8", errors="replace")

    def pdf_text(self, data: bytes) -> str:
        if self._left <= 0:
            raise DocumentError("El correo agotó su tiempo de OCR; el PDF escaneado requiere revisión manual")
        deadline = time.monotonic() + self._left
        texts = []
        size = 0
        try:
            for png in rendered_pages(data, self._max_pages, min(self._timeout, self._left)):
                text = self.image_text(png, deadline - time.monotonic())
                size += len(text)
                if size > MAX_PDF_TEXT:
                    raise DocumentError("El texto del OCR supera el límite")
                texts.append(text)
        finally:
            self._left = deadline - time.monotonic()
        return "\n".join(texts)


if __name__ == "__main__":
    render_worker()
