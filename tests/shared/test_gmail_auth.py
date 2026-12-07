import json

import pytest

from shared import gmail_auth
from shared.gmail_auth import MODIFY, READONLY, GoogleAuthError, GoogleSessionError


class Timeout(Exception):
    pass


class Revoked(Exception):
    pass


class Offline(Exception):
    pass


class Credentials:
    token = "nuevo"

    def __init__(self, granted):
        self.granted_scopes = granted
        self.scopes = granted

    def to_json(self):
        return json.dumps({"token": self.token})


def fake_flow(monkeypatch, credentials):
    class Flow:
        @classmethod
        def from_client_secrets_file(cls, path, scopes):
            Flow.scopes = scopes
            return cls()

        def run_local_server(self, **kwargs):
            return credentials

    monkeypatch.setattr(gmail_auth, "_google", lambda: (None, None, (Revoked, Offline), (Flow, Timeout)))
    return Flow


def test_sign_in_refuses_a_session_with_other_scopes(tmp_path, monkeypatch):
    secrets = tmp_path / "secret.json"
    secrets.write_text("{}", encoding="utf-8")
    fake_flow(monkeypatch, Credentials([READONLY, MODIFY]))
    with pytest.raises(GoogleAuthError, match="gmail.modify"):
        gmail_auth.sign_in(secrets, MODIFY)
    assert [path.name for path in tmp_path.iterdir()] == ["secret.json"]


def test_sign_in_returns_credentials_limited_to_the_scope(tmp_path, monkeypatch):
    secrets = tmp_path / "secret.json"
    secrets.write_text("{}", encoding="utf-8")
    granted = Credentials([MODIFY])
    flow = fake_flow(monkeypatch, granted)
    assert gmail_auth.sign_in(secrets, MODIFY) is granted
    assert flow.scopes == [MODIFY]
    with pytest.raises(GoogleAuthError, match="cliente OAuth"):
        gmail_auth.sign_in(tmp_path / "falta.json", MODIFY)


def test_silent_token_requires_a_saved_session(tmp_path, monkeypatch):
    monkeypatch.setattr(gmail_auth, "_google", lambda: (None, None, (Revoked, Offline), (None, None)))
    with pytest.raises(GoogleSessionError, match="ausente"):
        gmail_auth.silent_token(tmp_path / "token.json", READONLY)


def test_silent_token_refreshes_and_saves_only_when_expired(tmp_path, monkeypatch):
    class Stored:
        def __init__(self, valid):
            self.valid = valid
            self.token = "viejo"
            self.refresh_token = "r"
            self.refreshes = 0

        def refresh(self, request):
            self.refreshes += 1
            self.token = "renovado"

        def to_json(self):
            return json.dumps({"token": self.token})

    stored = {}

    class Loader:
        @staticmethod
        def from_authorized_user_file(path, scopes):
            Loader.scopes = scopes
            return stored["credentials"]

    monkeypatch.setattr(gmail_auth, "_google", lambda: (Loader, lambda: "request", (Revoked, Offline), (None, None)))
    path = tmp_path / "token.json"
    path.write_text("{}", encoding="utf-8")

    stored["credentials"] = Stored(valid=True)
    assert gmail_auth.silent_token(path, MODIFY)() == "viejo"
    assert Loader.scopes == [MODIFY]
    assert stored["credentials"].refreshes == 0 and path.read_text(encoding="utf-8") == "{}"

    stored["credentials"] = Stored(valid=False)
    assert gmail_auth.silent_token(path, MODIFY)() == "renovado"
    assert stored["credentials"].refreshes == 1
    assert json.loads(path.read_text(encoding="utf-8")) == {"token": "renovado"}
