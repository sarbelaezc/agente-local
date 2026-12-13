"""The local panel's server: loopback, Origin and CSRF checks and visible errors."""

from __future__ import annotations

import httpx
import pytest

from monthly_close.extraction import extract
from monthly_close.store import Store
from builders import FakeExtractionModel


@pytest.fixture
def panel(tmp_path, start_panel):
    store = Store(tmp_path / "test.sqlite3")
    url = start_panel(store)
    with httpx.Client(base_url=url, trust_env=False) as client:
        yield store, client, url


def test_panel_requires_origin_csrf_and_loopback_host(panel, preferences):
    store, client, url = panel
    state = client.get("/api/state").json()
    assert state["configured"] is False
    assert client.get("/?tab=year&month=2026-10&currency=COP").status_code == 200
    assert client.post("/api/config", json=preferences.to_dict()).status_code == 403
    headers = {"Origin": "https://evil.test", "X-CSRF-Token": state["csrf"]}
    assert client.post("/api/config", headers=headers, json=preferences.to_dict()).status_code == 403
    headers["Origin"] = url
    assert client.post("/api/config", headers=headers, json=preferences.to_dict()).status_code == 200
    assert store.preferences().accounts == ["Tarjeta A"]
    assert client.get("/api/state", headers={"Host": "evil.test"}).status_code == 403


def test_rejected_requests_with_a_body_always_get_their_403(panel):
    # The body of a rejected request is read and dropped: otherwise Windows can reset the
    # connection and the client sees a network error instead of the refusal.
    _, client, _ = panel
    csrf = client.get("/api/state").json()["csrf"]
    body = {"relleno": "x" * 20000}
    headers = {"Origin": "https://evil.test", "X-CSRF-Token": csrf}
    statuses = [client.post("/api/config", headers=headers, json=body).status_code for _ in range(300)]
    assert statuses == [403] * 300


def test_panel_validation_errors_are_visible(panel, preferences):
    _, client, url = panel
    state = client.get("/api/state").json()
    headers = {"Origin": url, "X-CSRF-Token": state["csrf"]}
    response = client.post("/api/decision", headers=headers, json={"id": "missing", "decision": "personal"})
    assert response.status_code == 400
    assert response.json()["error"]
    response = client.post("/api/config", headers=headers, json={})
    assert response.status_code == 400


def test_decision_api_requires_decimal_text_rate_and_saves_estimate(panel, preferences, mail):
    store, client, url = panel
    store.configure(preferences.to_dict())
    event = extract(mail, preferences, FakeExtractionModel())[0]
    store.import_message(mail.id, [event])
    headers = {"Origin": url, "X-CSRF-Token": client.get("/api/state").json()["csrf"]}
    payload = {"id": event["id"], "decision": "personal", "currency": "USD"}
    for rate in (None, 4200.5):
        response = client.post(
            "/api/decision", headers=headers, json={**payload, "exchange_rate": rate},
        )
        assert response.status_code == 400
        assert store.state()["transactions"][0]["decision"] is None
    response = client.post(
        "/api/decision", headers=headers, json={**payload, "exchange_rate": "4200.5"},
    )
    assert response.status_code == 200
    row = client.get("/api/state").json()["transactions"][0]
    assert row["currency"] == "USD"
    assert row["exchange_rate"] == "4200.5"
    assert row["cop_amount_minor"] == 518576928


# ---------------------------------------------------------------- every request the dashboard sends


@pytest.fixture
def configured(tmp_path, start_panel, preferences):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    url = start_panel(store, Categories())
    with httpx.Client(base_url=url, trust_env=False) as client:
        headers = {"Origin": url, "X-CSRF-Token": client.get("/api/state").json()["csrf"]}
        yield store, lambda path, body: client.post(path, headers=headers, json=body), client


class Categories:
    def suggest_categories(self, merchants, categories, examples=None):
        return {"suggestions": [{"merchant": merchants[0], "category": categories[0]}] if merchants else []}


@pytest.mark.parametrize("path,body,error", [
    ("/api/decision", {"id": 5, "decision": "personal"}, "Decisión inválida"),
    ("/api/decision-group", {"owner": "titular1", "group": "g", "decision": "personal", "scope": "todo"}, "Alcance"),
    ("/api/decision-group", {"owner": "titular1", "group": "g", "decision": "personal", "ids": "a"}, "Movimientos"),
    ("/api/decision-group", {"owner": "titular1", "group": "g", "decision": "personal", "ids": []}, "Movimientos"),
    ("/api/decision-group", {"owner": "titular1", "group": "g", "decision": "personal", "ids": [1]}, "Movimientos"),
    ("/api/between-owners", {"owner": "titular1", "group": "g", "value": "si"}, "entre titulares"),
    ("/api/rules/delete", {"id": "1"}, "Regla inválida"),
    ("/api/coverage", {"month": "2026-10", "status": "partial"}, "revisión manual"),
])
def test_malformed_dashboard_requests_change_nothing(configured, path, body, error):
    store, post, _ = configured
    answer = post(path, body)
    assert answer.status_code == 400 and error in answer.json()["error"]
    assert store.state()["coverage"] == []


def test_a_month_can_be_confirmed_as_reviewed_and_a_destination_rule_forgotten(configured):
    store, post, _ = configured
    assert post("/api/coverage", {"month": "2026-10", "status": "reviewed", "note": "Revisado a mano"}).json() == {"ok": True}
    assert [(row["month"], row["status"]) for row in store.state()["coverage"]] == [("2026-10", "reviewed")]
    answer = post("/api/group-rules/delete", {"owner": "titular1", "group": "tr:1234"})
    assert answer.status_code == 400  # no rule for that destination
    assert post("/api/nada", {}).status_code == 404


def test_a_saved_decision_is_reported_as_saved_when_only_the_reconciliation_fails(configured, monkeypatch):
    import sqlite3

    from builders import movement

    store, post, _ = configured
    store.import_message("m1", [movement("a", "FLYPASS PEAJE")])

    def busy(today):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(store, "update_reconciled_coverage", busy)
    answer = post("/api/decision", {"id": "a", "decision": "personal", "category": "Transporte"})
    # The decision was committed before the reconciliation: the page must not call it lost.
    assert answer.status_code == 200
    assert answer.json()["ok"] is True and "cobertura" in answer.json()["warning"]
    assert store.state()["transactions"][0]["decision"] == "personal"


def test_category_suggestions_are_saved_and_returned(configured):
    from builders import movement

    store, post, client = configured
    store.import_message("m1", [movement("a", "FLYPASS PEAJE")])
    answer = post("/api/category-suggestions", {}).json()
    assert list(answer["by_id"]) == ["a"]
    assert client.get("/api/otra").status_code == 404
