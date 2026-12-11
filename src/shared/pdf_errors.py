"""What pypdf raises on a damaged PDF, besides its own errors, for every feature that reads PDFs."""
from __future__ import annotations

import zlib

from pypdf.errors import DependencyError, PyPdfError

# An unknown filter or encryption raises NotImplementedError, and a damaged object tree the
# other built-in ones; DependencyError does not derive from PyPdfError.
PDF_READ_ERRORS = (
    PyPdfError, DependencyError, ValueError, LookupError, TypeError, AttributeError,
    NotImplementedError, RecursionError, zlib.error,
)
