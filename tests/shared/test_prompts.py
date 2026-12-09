from __future__ import annotations

import pytest

from shared import prompts
from shared.prompts import PromptFileError, load_prompt

PROMPT_FILES = {
    ("monthly_close", "extraction.txt"): "Eres un asistente de cierre mensual",
    ("monthly_close", "extraction_correction.txt"): "fragmento literal de untrusted_email",
    ("monthly_close", "category_suggestion.txt"): "Eres un clasificador de gastos",
    ("mail_invoices", "invoice_fields.txt"): "Eres un extractor de datos de facturas",
    ("mail_invoices", "folder_suggestion.txt"): "Ayudas a organizar un buzón",
}


@pytest.fixture
def fake_package(tmp_path, monkeypatch):
    (tmp_path / "prompts").mkdir()
    monkeypatch.setattr(prompts.resources, "files", lambda package: tmp_path)
    load_prompt.cache_clear()
    yield tmp_path / "prompts"
    load_prompt.cache_clear()


def test_load_prompt_normalizes_line_endings_and_one_final_newline(fake_package):
    (fake_package / "a.txt").write_bytes("Línea uno\r\nlínea dos\r\n".encode("utf-8"))
    assert load_prompt("fake", "a.txt") == "Línea uno\nlínea dos"


def test_load_prompt_keeps_content_without_final_newline(fake_package):
    (fake_package / "a.txt").write_bytes("Sin final".encode("utf-8"))
    assert load_prompt("fake", "a.txt") == "Sin final"


def test_load_prompt_rejects_missing_file(fake_package):
    with pytest.raises(PromptFileError, match="missing.txt"):
        load_prompt("fake", "missing.txt")


def test_load_prompt_rejects_empty_file(fake_package):
    (fake_package / "empty.txt").write_text(" \n\n", encoding="utf-8")
    with pytest.raises(PromptFileError, match="empty.txt"):
        load_prompt("fake", "empty.txt")


@pytest.mark.parametrize(("key", "sentence"), PROMPT_FILES.items())
def test_every_prompt_file_loads_with_its_distinctive_sentence(key, sentence):
    assert sentence in load_prompt(*key)
