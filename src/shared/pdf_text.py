"""Text of a PDF's pages, read within a time limit.

pypdf limits the size of each stream but not the work of drawing the same form again and
again: a PDF of 3 KB can ask for hours.
"""
from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from pypdf import PageObject, PdfReader

PDF_SECONDS = 30.0


class PdfTooSlow(ValueError):
    """The PDF was not read in time."""


class _Expired(BaseException):
    """Not an Exception: pypdf ignores those inside a form and goes on with the next one."""


@dataclass
class ReadingTime:
    """Seconds left to read text; several PDFs can share it, and only reading spends it."""

    left: float


def page_texts(pages: Iterable[PageObject], allowed: ReadingTime | None = None, layout: bool = False) -> Iterator[str]:
    """The text of each page; PdfTooSlow once the ``allowed`` time (``PDF_SECONDS``) is spent."""
    allowed = allowed or ReadingTime(PDF_SECONDS)
    limit = time.monotonic() + allowed.left

    def check(*_: object) -> None:
        if time.monotonic() > limit:
            raise _Expired

    try:
        for page in pages:
            check()
            # The layout mode takes no visitor, so the time is checked only between pages:
            # isolated_layout_texts reads a PDF that nobody vouches for.
            text = page.extract_text(extraction_mode="layout") if layout else page.extract_text(visitor_operand_before=check)
            yield text or ""
    except _Expired:
        raise PdfTooSlow("El PDF tardó demasiado en leerse") from None
    finally:
        allowed.left = limit - time.monotonic()


def isolated_layout_texts(content: bytes, password: str, allowed: ReadingTime | None = None) -> list[str]:
    """The layout text of each page, read in another process.

    pypdf's layout mode cannot be stopped inside a page, and one crafted page can ask for
    hours: the process is killed once the ``allowed`` time is spent (PdfTooSlow). The PDF
    and its password go through stdin, never the command line. ValueError when the other
    process reads nothing.
    """
    allowed = allowed or ReadingTime(PDF_SECONDS)
    request = json.dumps({"pdf": base64.b64encode(content).decode("ascii"), "password": password})
    started = time.monotonic()
    try:
        completed = subprocess.run(
            [sys.executable, "-P", "-m", "shared.pdf_text"], input=request.encode(),
            capture_output=True, timeout=max(0.0, allowed.left), check=False,
        )
    except subprocess.TimeoutExpired:
        raise PdfTooSlow("El PDF tardó demasiado en leerse") from None
    except OSError as exc:
        raise ValueError("No se pudo leer el PDF en otro proceso") from exc
    finally:
        allowed.left -= time.monotonic() - started
    if completed.returncode != 0:
        raise ValueError("No se pudo leer el PDF en otro proceso")
    pages = json.loads(completed.stdout)["pages"]
    if not isinstance(pages, list) or not all(isinstance(page, str) for page in pages):
        raise ValueError("No se pudo leer el PDF en otro proceso")
    return pages


def layout_worker() -> None:
    """The other process: a PDF and its password on stdin, the layout text of each page on stdout."""
    request = json.loads(sys.stdin.buffer.read())
    reader = PdfReader(io.BytesIO(base64.b64decode(request["pdf"])))
    if reader.is_encrypted:
        reader.decrypt(request["password"])
    print(json.dumps({"pages": [page.extract_text(extraction_mode="layout") or "" for page in reader.pages]}))


if __name__ == "__main__":
    layout_worker()
