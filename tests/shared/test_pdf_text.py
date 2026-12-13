import base64
import io
import json
import sys
import time
from types import SimpleNamespace
from io import BytesIO

import pytest
from pypdf import PdfReader

from tests.hostile_pdf import endless_pdf, wide_text_pdf
from shared import pdf_text


def test_a_pdf_that_never_ends_is_left_when_its_time_is_over():
    data = endless_pdf()
    assert len(data) < 5000
    started = time.monotonic()
    with pytest.raises(pdf_text.PdfTooSlow):
        list(pdf_text.page_texts(PdfReader(BytesIO(data)).pages, pdf_text.ReadingTime(1)))
    assert time.monotonic() - started < 15


@pytest.mark.parametrize("layout", [False, True])
def test_no_page_is_read_once_the_time_is_over(layout):
    class Page:
        def extract_text(self, **options):
            raise AssertionError("must not be read")

    with pytest.raises(pdf_text.PdfTooSlow):
        list(pdf_text.page_texts([Page()], pdf_text.ReadingTime(-1), layout))


def test_the_layout_text_read_in_another_process_is_the_same():
    data = wide_text_pdf(3, gap=50, password="clave")
    reader = PdfReader(BytesIO(data))
    reader.decrypt("clave")
    expected = list(pdf_text.page_texts(reader.pages, layout=True))
    allowed = pdf_text.ReadingTime(30)
    assert pdf_text.isolated_layout_texts(data, "clave", allowed) == expected
    assert "a" in expected[0] and 0 < allowed.left < 30


def test_a_page_whose_layout_never_ends_is_left_when_its_time_is_over():
    data = wide_text_pdf(8000)
    assert len(data) < 5000
    allowed = pdf_text.ReadingTime(2)
    started = time.monotonic()
    with pytest.raises(pdf_text.PdfTooSlow):
        pdf_text.isolated_layout_texts(data, "", allowed)
    assert time.monotonic() - started < 15 and allowed.left <= 0


def test_a_pdf_the_other_process_cannot_read_is_an_error():
    with pytest.raises(ValueError, match="otro proceso"):
        pdf_text.isolated_layout_texts(b"%PDF-1.7 no es un PDF", "")


@pytest.mark.parametrize("outcome", [OSError("sin python"), SimpleNamespace(returncode=0, stdout=b'{"pages": [1]}')])
def test_a_process_that_cannot_start_or_answers_something_else_is_an_error(monkeypatch, outcome):
    def run(*args, **kwargs):
        if isinstance(outcome, OSError):
            raise outcome
        return outcome

    monkeypatch.setattr(pdf_text.subprocess, "run", run)
    with pytest.raises(ValueError, match="otro proceso"):
        pdf_text.isolated_layout_texts(b"%PDF", "")


def test_the_other_process_reads_the_pdf_and_password_from_stdin(monkeypatch, capsys):
    data = wide_text_pdf(2, gap=50, password="clave")
    request = json.dumps({"pdf": base64.b64encode(data).decode(), "password": "clave"}).encode()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(request)))
    pdf_text.layout_worker()
    pages = json.loads(capsys.readouterr().out)["pages"]
    assert len(pages) == 1 and "a" in pages[0]
