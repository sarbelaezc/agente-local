"""What pypdf raises on a damaged PDF, besides its own errors, for every feature that reads PDFs."""
from __future__ import annotations

import zlib

from pypdf.errors import PyPdfError

PDF_READ_ERRORS = (PyPdfError, ValueError, KeyError, IndexError, TypeError, zlib.error)
