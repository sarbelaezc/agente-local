from __future__ import annotations

import httpx
import pytest

from shared.diagnosis import Missing, ollama_has_model


def test_a_missing_item_reads_as_what_next_step_and_guide_section():
    missing = Missing("el modelo x", "ejecuta ollama pull x", "2-ollama")
    assert missing.message == (
        "Falta el modelo x. Siguiente paso: ejecuta ollama pull x (docs/configuracion.md#2-ollama)"
    )


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ollama_has_model_reads_the_local_model_list():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}]})

    assert ollama_has_model("http://127.0.0.1:11434/", "qwen2.5:7b", client(handler)) is True
    assert ollama_has_model("http://127.0.0.1:11434", "otro:1b", client(handler)) is False
    assert seen == ["http://127.0.0.1:11434/api/tags"] * 2


@pytest.mark.parametrize("configured,listed,found", [
    ("qwen2.5", "qwen2.5:latest", True),
    ("qwen2.5:latest", "qwen2.5:latest", True),
    ("qwen2.5", "qwen2.5:7b", False),
    ("qwen2.5:7b", "qwen2.5", False),
])
def test_a_model_without_a_tag_is_the_latest_one(configured, listed, found):
    def handler(request):
        return httpx.Response(200, json={"models": [{"name": 5}, {"name": listed}]})

    assert ollama_has_model("http://127.0.0.1:11434", configured, client(handler)) is found


def test_ollama_has_model_is_none_when_ollama_does_not_answer():
    def refuse(request):
        raise httpx.ConnectError("sin conexion")

    assert ollama_has_model("http://127.0.0.1:11434", "m", client(refuse)) is None
    assert ollama_has_model("http://127.0.0.1:11434", "m", client(lambda r: httpx.Response(500))) is None


def test_ollama_has_model_never_contacts_a_non_local_address():
    def forbidden(request):
        raise AssertionError("no debe haber red")

    with pytest.raises(ValueError, match="local"):
        ollama_has_model("http://example.test:11434", "m", client(forbidden))


@pytest.mark.parametrize("payload", [{"models": "qwen2.5"}, ["qwen2.5"]])
def test_an_unreadable_model_list_means_the_model_is_missing(payload):
    assert ollama_has_model("http://127.0.0.1:11434", "qwen2.5", client(lambda request: httpx.Response(200, json=payload))) is False
