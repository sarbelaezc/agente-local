import time
from io import BytesIO

import pytest
from pypdf import PdfReader

from tests.hostile_pdf import endless_pdf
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
