from __future__ import annotations

import json

import pytest

from monthly_close import gmail_client, graph_client
from monthly_close.diagnosis import first_missing
from monthly_close.store import Store

CLIENT_ID = "11111111-2222-3333-4444-555555555555"
PLACEHOLDER = "00000000-0000-0000-0000-000000000000"
SETTINGS = {
    "ollama_url": "http://127.0.0.1:11434", "ollama_model": "local-test",
    "graph_client_id": CLIENT_ID, "max_messages": 50, "folder_scan_verified": True,
}
GMAIL_BOX = {"name": "personal", "provider": "gmail", "owner": "titular1", "verified": True}


def configure(data_dir, preferences, settings=None, files=("graph_token_cache.bin",), step_zero=True):
    """A data folder with runtime.json, session files and, optionally, step zero answered."""
    (data_dir / "runtime.json").write_text(json.dumps(settings or SETTINGS), encoding="utf-8")
    for name in files:
        (data_dir / name).write_text("{}", encoding="utf-8")
    if step_zero:
        Store(data_dir / "close.sqlite3").configure(preferences.to_dict())


def answering(found):
    return lambda url, model: found


def test_complete_configuration_has_nothing_missing(tmp_path, preferences):
    asked = []
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])

    def ollama(url, model):
        asked.append((url, model))
        return True

    assert first_missing(tmp_path, ollama) is None
    assert asked == [("http://127.0.0.1:11434", "local-test")]


def test_the_ollama_step_can_be_skipped(tmp_path, preferences):
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])

    def never(url, model):
        raise AssertionError("Ollama no debe consultarse")

    assert first_missing(tmp_path, answering(None)).what == "Ollama activo"
    assert first_missing(tmp_path, never, check_ollama=False) is None


def test_without_runtime_json_the_first_step_is_the_installation(tmp_path):
    missing = first_missing(tmp_path, answering(True))
    assert "runtime.json" in missing.what
    assert missing.anchor == "1-requisitos-e-instalación"


@pytest.mark.parametrize("client_id", [None, PLACEHOLDER, "no-es-un-id"])
def test_a_graph_mailbox_needs_the_azure_client_id(tmp_path, preferences, client_id):
    settings = {k: v for k, v in SETTINGS.items() if k != "graph_client_id"}
    configure(tmp_path, preferences, {**settings, **({"graph_client_id": client_id} if client_id else {})})
    missing = first_missing(tmp_path, answering(True))
    assert "graph_client_id" in missing.what
    assert missing.anchor == "4-app-de-microsoft-outlook"


def test_a_gmail_only_close_does_not_need_the_azure_app(tmp_path, preferences):
    settings = {**SETTINGS, "graph_client_id": PLACEHOLDER, "mailboxes": [GMAIL_BOX]}
    configure(tmp_path, preferences, settings, files=["gmail_client_secret.json", "gmail_token_personal.json"])
    assert first_missing(tmp_path, answering(True)) is None


def test_a_gmail_mailbox_needs_its_google_client_file(tmp_path, preferences):
    configure(tmp_path, preferences, {**SETTINGS, "mailboxes": [GMAIL_BOX]}, files=["gmail_token_personal.json"])
    missing = first_missing(tmp_path, answering(True))
    assert "gmail_client_secret.json" in missing.what
    assert missing.anchor == "5-cliente-de-google-gmail"


def test_every_mailbox_needs_its_saved_session(tmp_path, preferences):
    outlook = {"name": "casa", "provider": "graph", "owner": "titular1"}
    settings = {**SETTINGS, "owners": [{"name": "Ana"}, {"name": "Luis"}], "mailboxes": [outlook, {**GMAIL_BOX, "owner": "titular2"}]}
    configure(tmp_path, preferences, settings, files=[graph_client.CACHE_NAME, "gmail_client_secret.json"])
    missing = first_missing(tmp_path, answering(True))
    assert "personal" in missing.what and "login -Mailbox personal" in missing.next_step
    assert missing.anchor == "6-cierre-mensual-runtimejson-y-paso-0"


def test_step_zero_must_be_answered(tmp_path, preferences):
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME], step_zero=False)
    missing = first_missing(tmp_path, answering(True))
    assert "paso 0" in missing.what
    assert missing.anchor == "6-cierre-mensual-runtimejson-y-paso-0"


def test_approved_senders_are_required(tmp_path, make_preferences):
    configure(tmp_path, make_preferences(approved_senders=[]), files=[graph_client.CACHE_NAME])
    missing = first_missing(tmp_path, answering(True))
    assert "remitentes" in missing.what
    assert missing.anchor == "6-cierre-mensual-runtimejson-y-paso-0"


def test_an_unverified_mailbox_is_named_with_its_key(tmp_path, preferences):
    configure(tmp_path, preferences, {**SETTINGS, "folder_scan_verified": False}, files=[graph_client.CACHE_NAME])
    missing = first_missing(tmp_path, answering(True))
    assert "folder_scan_verified" in missing.what and "principal" in missing.what
    assert missing.anchor == "6-cierre-mensual-runtimejson-y-paso-0"


@pytest.mark.parametrize("found,text", [(None, "Ollama activo"), (False, "local-test")])
def test_ollama_must_answer_and_have_the_model(tmp_path, preferences, found, text):
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])
    missing = first_missing(tmp_path, answering(found))
    assert text in missing.what
    assert missing.anchor == "2-ollama"


def test_diagnosis_never_contacts_a_mailbox(tmp_path, preferences, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("el diagnostico no debe abrir un cliente de correo")

    monkeypatch.setattr(graph_client, "GraphClient", forbidden)
    monkeypatch.setattr(gmail_client, "GmailClient", forbidden)
    monkeypatch.setattr(graph_client, "silent_token", forbidden)
    monkeypatch.setattr(gmail_client, "silent_token", forbidden)
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])
    assert first_missing(tmp_path, answering(True)) is None


def test_custom_household_owners_own_the_mailboxes(tmp_path, preferences):
    from monthly_close.domain import OWNERS
    box = {"name": "casa", "provider": "graph", "owner": "titular1"}
    settings = {**SETTINGS, "owners": [{"name": "Ana"}, {"name": "Luis"}], "mailboxes": [
        box, {"name": "luis", "provider": "graph", "owner": "titular2", "origin": "outlook.com/luis",
              "token_cache": "otro.bin"},
    ]}
    configure(tmp_path, preferences, settings, files=[graph_client.CACHE_NAME, "otro.bin"])
    OWNERS.clear()
    OWNERS["titular1"] = "Titular 1"  # as a fresh process starts: only the default member
    assert first_missing(tmp_path, answering(True)) is None


def test_an_invalid_owners_list_stops_with_its_own_error(tmp_path, preferences):
    configure(tmp_path, preferences, {**SETTINGS, "owners": "mal"})
    with pytest.raises(ValueError, match="owners"):
        first_missing(tmp_path, answering(True))


def test_unreadable_saved_answers_are_not_reported_as_missing_step_zero(tmp_path, preferences):
    import sqlite3
    configure(tmp_path, preferences, files=[graph_client.CACHE_NAME])
    with sqlite3.connect(tmp_path / "close.sqlite3") as db:
        db.execute("UPDATE settings SET value='no es json' WHERE id=1")
    with pytest.raises(ValueError):
        first_missing(tmp_path, answering(True))
