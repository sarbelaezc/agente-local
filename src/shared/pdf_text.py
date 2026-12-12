"""Text of a PDF's pages, read within a time limit.

pypdf limits the size of each stream but not the work of drawing the same form again and
again: a PDF of 3 KB can ask for hours.
"""
from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from pypdf import PageObject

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
            # The layout mode takes no visitor, but it never enters a form.
            text = page.extract_text(extraction_mode="layout") if layout else page.extract_text(visitor_operand_before=check)
            yield text or ""
    except _Expired:
        raise PdfTooSlow("El PDF tardó demasiado en leerse") from None
    finally:
        allowed.left = limit - time.monotonic()
