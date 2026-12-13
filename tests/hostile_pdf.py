"""Tiny synthetic PDFs that ask for hours of work."""
from __future__ import annotations

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject,
)


def endless_pdf(text: bytes = b"") -> bytes:
    """Nested forms, each drawn ten times by the next one: 10^8 drawings in about 3 KB."""
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    # The innermost form also holds many empty texts, so few drawings already take long to read.
    for content in [b"BT /F1 1 Tf (" + text + b") Tj " + b"() Tj " * 50_000 + b"ET"] + [b"/X Do " * 10] * 7:
        form = DecodedStreamObject()
        form.set_data(content)
        form.update({
            NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
            NameObject("/BBox"): ArrayObject([NumberObject(n) for n in (0, 0, 200, 200)]),
            NameObject("/Resources"): resources,
        })
        drawn = writer._add_object(form.flate_encode())
        resources = DictionaryObject({NameObject("/XObject"): DictionaryObject({NameObject("/X"): drawn})})
    page[NameObject("/Resources")] = resources
    contents = DecodedStreamObject()
    contents.set_data(b"/X Do " * 10)
    page[NameObject("/Contents")] = writer._add_object(contents)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def wide_text_pdf(operators: int, gap: int = 500_000, password: str | None = None) -> bytes:
    """One page of texts far apart: pypdf's layout mode pads each with up to 10,000 spaces
    and copies the whole line again every time, so the work grows with the square."""
    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    contents = DecodedStreamObject()
    contents.set_data(b"BT /F1 10 Tf " + f"{gap} 0 Td (a) Tj ".encode() * operators + b"ET")
    page[NameObject("/Contents")] = writer._add_object(contents.flate_encode())
    if password is not None:
        writer.encrypt(password)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()
