"""Invoice mailbox over Gmail: the allow-list of its HTTP client, with fictitious data only."""
from __future__ import annotations

import json

import pytest

from mail_invoices import gmail_mailbox as gmb
from mail_invoices.gmail_mailbox import GMAIL_ROOT, InvoiceGmailClient, validate_gmail_request
from mail_invoices.graph_mailbox import MailboxError
from shared import gmail_auth
from shared.gmail_auth import MODIFY, READONLY, GoogleAuthError

MODIFY_URL = f"{GMAIL_ROOT}/messages/18c2f0a/modify"
MOVE = {"addLabelIds": ["Label_12"], "removeLabelIds": ["INBOX"]}


class Response:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code, self._payload, self.headers, self.content = status_code, payload, headers or {}, b""

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class Http:
    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def get(self, url, params=None, headers=None):
        self.requests.append(("GET", url, headers, params))
        return self.responses.pop(0)

    def post(self, url, json=None, headers=None):
        self.requests.append(("POST", url, headers, json))
        return self.responses.pop(0)

    def close(self):
        pass


def client(*responses):
    http = Http(*responses)
    return InvoiceGmailClient(lambda: "token", http=http, sleep=lambda seconds: None), http


def test_gmail_client_allows_reads_and_the_single_move():
    validate_gmail_request("GET", f"{GMAIL_ROOT}/messages?q=has%3Aattachment&maxResults=100", None)
    validate_gmail_request("GET", f"{GMAIL_ROOT}/labels", None)
    validate_gmail_request("POST", MODIFY_URL, MOVE)
    gmail_client, http = client(Response(payload={"id": "18c2f0a"}))
    assert gmail_client.post_json(MODIFY_URL, MOVE) == {"id": "18c2f0a"}
    headers = http.requests[0][2]
    assert headers["Authorization"] == "Bearer token" and "Prefer" not in headers


@pytest.mark.parametrize("method, url, payload", [
    ("POST", f"{GMAIL_ROOT}/messages/x/trash", {}),
    ("DELETE", f"{GMAIL_ROOT}/messages/x", None),
    ("POST", f"{GMAIL_ROOT}/messages/send", {}),
    ("POST", f"{GMAIL_ROOT}/labels", {"name": "Nueva"}),
    ("POST", MODIFY_URL, {"addLabelIds": ["Label_1", "Label_2"], "removeLabelIds": ["INBOX"]}),
    ("POST", MODIFY_URL, {"addLabelIds": ["Label_1"], "removeLabelIds": ["UNREAD"]}),
    ("POST", MODIFY_URL, {"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX", "UNREAD"]}),
    ("POST", MODIFY_URL, {"addLabelIds": ["INBOX"], "removeLabelIds": ["INBOX"]}),
    ("POST", MODIFY_URL, {"addLabelIds": ["TRASH"], "removeLabelIds": ["INBOX"]}),
    ("POST", MODIFY_URL, {"addLabelIds": ["Label_x"], "removeLabelIds": ["INBOX"]}),
    ("POST", MODIFY_URL, {"addLabelIds": "Label_1", "removeLabelIds": ["INBOX"]}),
    ("POST", MODIFY_URL, {"addLabelIds": ["Label_1"]}),
    ("POST", MODIFY_URL, {**MOVE, "extra": 1}),
    ("POST", MODIFY_URL, None),
    ("POST", MODIFY_URL, []),
    ("GET", "https://gmail.googleapis.com.evil.example/gmail/v1/users/me/messages", None),
    ("GET", "http://gmail.googleapis.com/gmail/v1/users/me/messages", None),
    ("GET", "https://www.googleapis.com/gmail/v1/users/me/messages", None),
    ("GET", "https://user:pw@gmail.googleapis.com/gmail/v1/users/me/messages", None),
    ("GET", "https://gmail.googleapis.com:8443/gmail/v1/users/me/messages", None),
    ("GET", f"{GMAIL_ROOT}/../users/other/messages", None),
    ("GET", f"{GMAIL_ROOT}/messages/%2e%2e/x", None),
    ("GET", "https://gmail.googleapis.com/gmail/v1/users/other/messages", None),
    ("POST", f"{MODIFY_URL}?alt=json", MOVE),
    ("POST", f"{MODIFY_URL}#x", MOVE),
    ("POST", f"{GMAIL_ROOT}/messages//modify", MOVE),
    ("POST", f"{GMAIL_ROOT}/messages/a/b/modify", MOVE),
    ("POST", f"{GMAIL_ROOT}/threads/x/modify", MOVE),
    ("POST", f"{GMAIL_ROOT}/messages/a%2Fb/modify", MOVE),
    ("POST", GMAIL_ROOT + r"/messages/x\..\..\threads\T/modify", MOVE),
    ("POST", f"{GMAIL_ROOT}/messages/a;x/modify", MOVE),
    ("post", MODIFY_URL, MOVE),
    ("Get", f"{GMAIL_ROOT}/messages", None),
])
def test_gmail_client_refuses_anything_else(method, url, payload):
    with pytest.raises(MailboxError, match="Operación de Gmail no permitida"):
        validate_gmail_request(method, url, payload)
    gmail_client, http = client()
    with pytest.raises(MailboxError, match="Gmail no permitida"):
        gmail_client._send(method, url, payload=payload)
    assert http.requests == []


def test_gmail_reads_wait_on_quota_errors_and_server_errors():
    quota = Response(403, {"error": {"code": 403, "message": "slow", "errors": [{"reason": "userRateLimitExceeded"}]}})
    gmail_client, http = client(quota, Response(503), Response(payload={"messages": []}))
    assert gmail_client.get_json(f"{GMAIL_ROOT}/messages") == {"messages": []}
    assert len(http.requests) == 3


def test_a_quota_403_on_the_move_waits_but_other_403_stops():
    quota = Response(403, {"error": {"errors": [{"reason": "rateLimitExceeded"}]}})
    gmail_client, http = client(quota, Response(payload={"id": "18c2f0a"}))
    assert gmail_client.post_json(MODIFY_URL, MOVE) == {"id": "18c2f0a"}
    gmail_client, http = client(Response(403, {"error": {"errors": [{"reason": "insufficientPermissions"}]}}))
    with pytest.raises(MailboxError, match="Gmail respondio 403"):
        gmail_client.get_json(f"{GMAIL_ROOT}/messages")
    assert len(http.requests) == 1


def test_gmail_token_path_lives_in_the_invoice_data_folder():
    assert gmb.gmail_token_path().parts[-2:] == ("MailInvoiceAgent", "gmail_token.json")


class Credentials:
    token = "nuevo"

    def __init__(self, granted):
        self.granted_scopes = self.scopes = granted

    def to_json(self):
        return json.dumps({"token": self.token})


@pytest.mark.parametrize("granted", [[READONLY], [READONLY, MODIFY]])
def test_invoice_gmail_session_requires_exactly_modify(tmp_path, monkeypatch, granted):
    secrets = tmp_path / "secret.json"
    secrets.write_text("{}", encoding="utf-8")

    class Flow:
        @classmethod
        def from_client_secrets_file(cls, path, scopes):
            return cls()

        def run_local_server(self, **kwargs):
            return Credentials(granted)

    monkeypatch.setattr(gmail_auth, "_google", lambda: (None, None, (Exception, Exception), (Flow, TimeoutError)))
    with pytest.raises(GoogleAuthError, match="permisos distintos de gmail.modify"):
        gmail_auth.sign_in(secrets, MODIFY)
    assert [path.name for path in tmp_path.iterdir()] == ["secret.json"]


def test_a_negative_retry_budget_names_gmail():
    http = Http()
    gmail_client = InvoiceGmailClient(lambda: "token", http=http, retries=-1)
    with pytest.raises(MailboxError, match="reintentos de Gmail"):
        gmail_client.get_json(f"{GMAIL_ROOT}/messages")
    assert http.requests == []
