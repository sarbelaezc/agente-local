import json

import httpx
import pytest

from shared.local_model import LocalModelError, PromptTooLongError
from monthly_close.model import SCHEMA, OllamaJsonModel

USER = json.dumps({
    "categories": ["Compras"], "accounts": ["Tarjeta A"], "excluded_accounts": [],
    "default_currency": "COP",
    "untrusted_email": "Compra del 01/03/2026 por $12.345,67 y COP 800.00.",
})


def test_model_requires_boolean_and_all_event_fields_without_proxy(monkeypatch):
    seen = []
    real_client = httpx.Client

    def handle(request):
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(200, json={"message": {"content": '{"events":[]}'}})

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        return real_client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    assert OllamaJsonModel("http://127.0.0.1:11434", "test").complete_json("system", USER) == {
        "events": [],
    }
    schema = seen[0]["format"]
    event = schema["properties"]["events"]["items"]
    assert event["properties"]["savings"] == {"type": "boolean"}
    assert set(event["required"]) == set(event["properties"])
    assert "unknown" in event["properties"]["kind"]["enum"]
    assert event["properties"]["category"]["enum"] == ["Compras"]
    assert event["properties"]["account"]["enum"] == ["Tarjeta A", "Desconocida"]
    assert event["properties"]["currency"]["enum"] == ["COP"]
    assert event["properties"]["date_text"]["enum"] == ["", "01/03/2026"]
    assert event["properties"]["amount_text"]["enum"] == ["$12.345,67", "COP 800.00"]
    assert "enum" not in SCHEMA["properties"]["events"]["items"]["properties"]["amount_text"]
    assert "enum" not in SCHEMA["properties"]["events"]["items"]["properties"]["category"]
    assert "tools" not in seen[0]
    # Ollama must refuse a prompt that does not fit, never cut its instructions.
    assert seen[0]["truncate"] is False and seen[0]["options"]["num_ctx"] == 8192


def test_a_prompt_longer_than_the_context_is_reported_apart(monkeypatch):
    real_client = httpx.Client
    refusal = {"error": "request (28927 tokens) exceeds the available context size (8192 tokens), try increasing it"}
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda request: httpx.Response(400, json=refusal)), **kwargs,
    ))
    with pytest.raises(PromptTooLongError):
        OllamaJsonModel("http://127.0.0.1:11434", "test").complete_json("system", USER)


@pytest.mark.parametrize("source,amount", [
    ("Compraste USD $12.34 en AMAZON MKTPLACE.", "USD $12.34"),
    ("Compraste USD12.34 en AMAZON MKTPLACE.", "USD12.34"),
    ("Compraste US$12.34 en AMAZON MKTPLACE.", "US$12.34"),
])
def test_model_preserves_explicit_usd_instead_of_forcing_cop(monkeypatch, source, amount):
    seen = []
    real_client = httpx.Client

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"events":[]}'}})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    context = json.loads(USER)
    context["untrusted_email"] = source
    OllamaJsonModel("http://127.0.0.1:11434", "test").complete_json(
        "system", json.dumps(context),
    )
    properties = seen[0]["format"]["properties"]["events"]["items"]["properties"]
    assert properties["currency"]["enum"] == ["USD"]
    assert properties["amount_text"]["enum"] == [amount]


@pytest.mark.parametrize("payload", [
    {}, {"message": None}, {"message": {"content": "not-json"}},
    {"message": {"content": "[]"}}, {"message": {"content": "x" * 20001}},
])
def test_model_rejects_bad_envelopes(monkeypatch, payload):
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)), **kwargs,
    ))
    with pytest.raises(LocalModelError):
        OllamaJsonModel("http://127.0.0.1:11434", "test").complete_json("system", USER)


@pytest.mark.parametrize("source,expected", [
    ("Total $ 1.234,56; aporte COP$800.00.", ["$ 1.234,56", "COP$800.00"]),
    ("Total €12,50 y £ 50.", ["£ 50", "€12,50"]),
    ("Total $1 234,56.", ["$1 234,56"]),
    ("Importe 1234,56. Fecha 01/03/2026. Cuenta 123456.", None),
])
def test_amount_constraints_only_use_literal_currency_marked_amounts(
    monkeypatch, source, expected,
):
    seen = []
    real_client = httpx.Client

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"events":[]}'}})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    context = json.loads(USER)
    context["untrusted_email"] = source
    OllamaJsonModel("http://127.0.0.1:11434", "test").complete_json(
        "system", json.dumps(context),
    )
    properties = seen[0]["format"]["properties"]["events"]["items"]["properties"]
    assert properties["amount_text"].get("enum") == expected


def test_suggest_categories_constrains_merchants_and_categories(monkeypatch):
    seen = []
    real_client = httpx.Client

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": '{"suggestions":[]}'}})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    model = OllamaJsonModel("http://127.0.0.1:11434", "test")
    assert model.suggest_categories(["FLYPASS"], ["Transporte"]) == {"suggestions": []}
    item = seen[0]["format"]["properties"]["suggestions"]["items"]["properties"]
    assert item["merchant"]["enum"] == ["FLYPASS"] and item["category"]["enum"] == ["Transporte"]
    assert "tools" not in seen[0]


def test_an_unreachable_ollama_is_a_model_error(monkeypatch):
    real_client = httpx.Client

    def refuse(request):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(refuse), **kwargs))
    with pytest.raises(LocalModelError, match="no pudo generar"):
        OllamaJsonModel("http://127.0.0.1:11434", "test").complete_json("system", USER)
