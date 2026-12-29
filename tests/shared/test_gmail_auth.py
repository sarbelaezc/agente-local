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


@pytest.mark.parametrize("granted", [[READONLY], [READONLY, MODIFY]])
def test_sign_in_refuses_a_session_with_other_scopes(tmp_path, monkeypatch, granted):
    secrets = tmp_path / "secret.json"
    secrets.write_text("{}", encoding="utf-8")
    fake_flow(monkeypatch, Credentials(granted))
    with pytest.raises(GoogleAuthError, match="permisos distintos de gmail.modify"):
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


class Expired:
    """A saved session that needs a refresh, which fails with the given error."""

    valid = False
    token = "viejo"

    def __init__(self, error=None, refresh_token="r"):
        self.error, self.refresh_token = error, refresh_token

    def refresh(self, request):
        raise self.error

    def to_json(self):
        return json.dumps({"token": self.token})


def saved_session(tmp_path, monkeypatch, credentials=None, unreadable=False):
    class Loader:
        @staticmethod
        def from_authorized_user_file(path, scopes):
            if unreadable:
                raise ValueError("no es una sesión")
            return credentials

    monkeypatch.setattr(gmail_auth, "_google", lambda: (Loader, lambda: "request", (Revoked, Offline), (None, None)))
    path = tmp_path / "token.json"
    path.write_text("{}", encoding="utf-8")
    return path


@pytest.mark.parametrize("credentials,error,message", [
    (Expired(Revoked("invalid_grant")), GoogleSessionError, "vencida o revocada"),
    (Expired(Offline("sin red")), GoogleAuthError, "No se pudo contactar con Google"),
    (Expired(refresh_token=None), GoogleSessionError, "Sesión de Google vencida"),
])
def test_a_failed_renewal_stops_and_keeps_the_saved_session(tmp_path, monkeypatch, credentials, error, message):
    path = saved_session(tmp_path, monkeypatch, credentials)
    token = gmail_auth.silent_token(path, READONLY)
    with pytest.raises(error, match=message):
        token()
    assert path.read_text(encoding="utf-8") == "{}"


def test_an_unreadable_saved_session_asks_for_a_new_sign_in(tmp_path, monkeypatch):
    path = saved_session(tmp_path, monkeypatch, unreadable=True)
    with pytest.raises(GoogleSessionError, match="ilegible"):
        gmail_auth.silent_token(path, READONLY)


def test_a_sign_in_nobody_completes_in_time_stops(tmp_path, monkeypatch):
    secrets = tmp_path / "secret.json"
    secrets.write_text("{}", encoding="utf-8")
    flow = fake_flow(monkeypatch, None)
    flow.run_local_server = lambda self, **kwargs: (_ for _ in ()).throw(Timeout())
    with pytest.raises(GoogleSessionError, match="a tiempo"):
        gmail_auth.sign_in(secrets, READONLY, timeout_seconds=1)


def test_a_session_without_an_access_token_is_never_saved(tmp_path):
    credentials = Credentials([READONLY])
    credentials.token = ""
    with pytest.raises(GoogleSessionError, match="token de acceso"):
        gmail_auth.save(credentials, tmp_path / "token.json")
    assert list(tmp_path.iterdir()) == []
