"""PDF text + metadata extraction with pypdf.

pypdf is chosen over pymupdf because it is pure Python (no native
dependencies, keeps the Docker image slim) and covers exactly what we
need: page text and the document information dictionary.
"""

from __future__ import annotations

import io
import logging

import pypdf

from .schemas import Extraction

logger = logging.getLogger(__name__)


class ExtractionError(RuntimeError):
    """Raised when a PDF cannot be opened or read."""


def extract_pdf(data: bytes) -> Extraction:
    """Extract full text and metadata from a PDF document."""
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt("")
    except Exception as exc:  # pypdf raises assorted errors on broken input
        raise ExtractionError(f"cannot open PDF: {exc}") from exc

    pages: list[str] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # one broken page must not sink the whole job
            logger.warning("page %s failed text extraction", index)
            pages.append("")

    doc_info = reader.metadata
    meta: dict[str, object] = dict(doc_info) if doc_info is not None else {}
    text = "\n".join(pages)
    return Extraction(
        title=_clean(meta.get("/Title")),
        author=_clean(meta.get("/Author")),
        page_count=len(reader.pages),
        word_count=len(text.split()),
        text=text,
    )


def _clean(value: object) -> str | None:
    """Normalise a pypdf metadata value: None/empty -> None, else stripped str."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None
