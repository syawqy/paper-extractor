"""Extraction tests: hand-built PDFs run through pypdf."""

from __future__ import annotations

import pytest

from app.extract import ExtractionError, extract_pdf
from tests.helpers import make_pdf


def test_extracts_text_and_metadata() -> None:
    data = make_pdf(
        [["Distributed systems are hard.", "Consensus is the core problem."]],
        title="Consensus Notes",
        author="A. Researcher",
    )
    result = extract_pdf(data)
    assert result.page_count == 1
    assert "Consensus is the core problem" in result.text
    assert result.title == "Consensus Notes"
    assert result.author == "A. Researcher"
    assert result.word_count == len(result.text.split())


def test_extracts_multiple_pages() -> None:
    data = make_pdf([["Page one text"], ["Page two text"]])
    result = extract_pdf(data)
    assert result.page_count == 2
    assert "Page one" in result.text
    assert "Page two" in result.text


def test_garbage_raises_extraction_error() -> None:
    with pytest.raises(ExtractionError):
        extract_pdf(b"definitely not a pdf")
