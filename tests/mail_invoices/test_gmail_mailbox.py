"""Invoice mailbox over Gmail: the allow-list of its HTTP client, with fictitious data only."""
from __future__ import annotations

import base64
import json
from datetime import date, datetime, timezone
from urllib.parse import unquote, urlparse

import pytest

from mail_invoices import gmail_mailbox as gmb
from mail_invoices.gmail_mailbox import GMAIL_ROOT, GmailMailbox, InvoiceGmailClient, validate_gmail_request
from mail_invoices.mailbox import MailboxError
from mail_invoices.settings import MailSettings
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
    http = Http(quota, Response(503), Response(payload={"messages": []}))
    waits = []
    gmail_client = InvoiceGmailClient(lambda: "token", http=http, sleep=waits.append)
    assert gmail_client.get_json(f"{GMAIL_ROOT}/messages") == {"messages": []}
    # The quota is per minute, as in the monthly close; a server error waits the usual 5 s.
    assert waits == [15.0, 5.0]


def test_gmail_gives_up_after_the_quota_schedule():
    quota = Response(429)
    http = Http(*[quota] * 5)
    waits = []
    gmail_client = InvoiceGmailClient(lambda: "token", http=http, sleep=waits.append)
    with pytest.raises(MailboxError, match="429"):
        gmail_client.get_json(f"{GMAIL_ROOT}/messages")
    assert waits == [15.0, 30.0, 60.0, 60.0] and len(http.requests) == 5


def test_a_quota_403_on_the_move_waits_but_other_403_stops():
    quota = Response(403, {"error": {"errors": [{"reason": "rateLimitExceeded"}]}})
    gmail_client, http = client(quota, Response(payload={"id": "18c2f0a"}))
    assert gmail_client.post_json(MODIFY_URL, MOVE) == {"id": "18c2f0a"}
    gmail_client, http = client(Response(403, {"error": {"errors": [{"reason": "insufficientPermissions"}]}}))
    with pytest.raises(MailboxError, match="Gmail respondió 403"):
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


# ------------------------------------------------------------------ the mailbox over Gmail


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


def raw_message(identifier, subject="Factura FE-1", sender="Tienda <facturas@tienda.example>", labels=("INBOX", "UNREAD")):
    return {
        "id": identifier, "labelIds": list(labels), "snippet": "Adjuntamos su factura",
        "internalDate": str(int(datetime(2026, 12, 1, 15, tzinfo=timezone.utc).timestamp() * 1000)),
        "payload": {"headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]},
    }


class FakeGmail:
    """Scripted Gmail routes; records every request and applies the allowed move."""

    def __init__(self):
        self.labels = [
            {"id": "INBOX", "name": "INBOX", "type": "system"},
            {"id": "TRASH", "name": "TRASH", "type": "system"},
            {"id": "Label_1", "name": "Facturas/Luz", "type": "user"},
            {"id": "Label_2", "name": "Salud", "type": "user"},
        ]
        self.messages = {"m1": raw_message("m1")}
        self.messages["m1"]["payload"].update({
            "mimeType": "multipart/mixed",
            "parts": [
                {"mimeType": "text/plain", "filename": "", "body": {"data": b64("Cuerpo de la factura FE-1".encode())}},
                {"mimeType": "application/pdf", "filename": "..\\FE-1.pdf", "body": {"attachmentId": "a1", "size": 8}},
                {"mimeType": "image/png", "filename": "logo.png", "body": {"attachmentId": "a2", "size": 8}},
                {"mimeType": "application/zip", "filename": "enorme.zip", "body": {"attachmentId": "a3", "size": 99_999_999}},
            ],
        })
        self.listed = ["m1"]
        self.listed_raw = None
        self.files = {"a1": b"%PDF-1.4"}
        self.requests, self.moves, self.verified_stays = [], [], False

    def get_json(self, url, params=None):
        validate_gmail_request("GET", url, None)
        self.requests.append(("GET", url, params))
        path = unquote(urlparse(url).path).removeprefix("/gmail/v1/users/me/")
        if path == "labels":
            return {"labels": self.labels}
        if path == "messages" and self.listed_raw is not None:
            return {"messages": self.listed_raw}
        if path == "messages":
            return {"messages": [{"id": identifier} for identifier in self.listed]}
        _, identifier, *rest = path.split("/")
        if identifier not in self.messages:
            raise MailboxError("Gmail respondio 404", status=404)
        if rest:
            return {"data": b64(self.files[rest[1]])}
        return self.messages[identifier]

    def get_bytes(self, url):
        raise AssertionError("not used")

    def post_json(self, url, payload):
        validate_gmail_request("POST", url, payload)
        self.requests.append(("POST", url, payload))
        identifier = unquote(urlparse(url).path).split("/")[-2]
        self.moves.append((identifier, payload["addLabelIds"][0]))
        if not self.verified_stays:
            labels = self.messages[identifier]["labelIds"]
            labels[:] = [label for label in labels if label not in payload["removeLabelIds"]] + payload["addLabelIds"]
        return {"id": identifier}


@pytest.fixture
def gmail():
    return FakeGmail()


@pytest.fixture
def box(gmail):
    return GmailMailbox(gmail)


def approved(**changes):
    return {"conversation": "m1", "sender": "facturas@tienda.example", "subject": "Factura FE-1",
            "eligible": True, **changes}


def posts(gmail):
    return [request for request in gmail.requests if request[0] == "POST"]


def test_gmail_folders_are_existing_user_labels(box):
    assert [(folder.path, folder.id) for folder in box.folders()] == [("Facturas/Luz", "Label_1"), ("Salud", "Label_2")]
    assert box.folder("Facturas/Luz").name == "Luz"
    assert box.inbox_id() == "INBOX"


def test_gmail_candidates_come_from_inbox_within_days(box, gmail):
    gmail.messages["m2"] = raw_message("m2", subject="Promocion", sender="ofertas@tienda.example")
    gmail.messages["m2"]["snippet"] = "Descuentos"
    gmail.listed = ["m1", "m2"]
    found = box.candidates(30, date.today())
    assert [(c.id, c.sender, c.subject, c.unread) for c in found] == [("m1", "facturas@tienda.example", "Factura FE-1", True)]
    assert found[0].received == datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
    params = gmail.requests[0][2]
    since = int(datetime.combine(date.fromordinal(date.today().toordinal() - 30), datetime.min.time(), timezone.utc).timestamp())
    assert params["labelIds"] == "INBOX" and params["q"] == f"after:{since} has:attachment"


def test_gmail_folder_messages_list_one_label_up_to_the_limit(box, gmail, monkeypatch):
    for identifier in ("m2", "m3"):
        gmail.messages[identifier] = raw_message(identifier)
    gmail.listed = ["m1", "m2", "m3"]
    found = box.folder_messages(box.folder("Salud"), 365, date.today(), 2)
    assert [c.id for c in found] == ["m1", "m2"]
    assert gmail.requests[1][2]["labelIds"] == "Label_2"
    # A label full of other attachments stops at the scan limit instead of failing.
    monkeypatch.setattr("mail_invoices.gmail_mailbox.CANDIDATE_SCAN_LIMIT", 1)
    assert [c.id for c in box.folder_messages(box.folder("Salud"), 365, date.today(), 5)] == ["m1"]


def test_gmail_message_reads_body_and_labels(box):
    detail = box.message("m1")
    assert (detail.sender, detail.subject, detail.body) == ("facturas@tienda.example", "Factura FE-1", "Cuerpo de la factura FE-1")
    assert detail.label_ids == frozenset({"INBOX", "UNREAD"})


def test_gmail_message_without_a_text_part_has_an_empty_body_and_is_read(box, gmail):
    gmail.messages["m1"]["payload"]["parts"] = [
        {"mimeType": "application/pdf", "filename": "FE-1.pdf", "body": {"attachmentId": "a1", "size": 8}},
    ]
    detail = box.message("m1")
    assert detail.body == "" and detail.subject == "Factura FE-1"


def test_gmail_folder_of(box, gmail):
    assert box.folder_of("m1") == "INBOX"
    assert box.folder_of("zz") is None
    gmail.messages["m1"]["labelIds"] = ["Label_2"]
    assert box.folder_of("m1") == "OTRA"


def test_gmail_attachments_keep_supported_types_and_limits(box, tmp_path):
    saved, errors = box.download_attachments("m1", tmp_path / "a")
    assert [path.name for path in saved] == ["FE-1.pdf"] and saved[0].read_bytes() == b"%PDF-1.4"
    assert errors == ["enorme.zip: supera los 10 MB"]


def test_gmail_attachment_with_inline_data_is_saved_under_the_same_limits(box, gmail, tmp_path):
    inline = base64.urlsafe_b64encode(b"%PDF-inline").decode()
    gmail.messages["m1"]["payload"]["parts"] = [
        {"mimeType": "application/pdf", "filename": "../FE-2.pdf", "body": {"data": inline, "size": 11}},
        {"mimeType": "application/zip", "filename": "enorme.zip", "body": {"data": inline, "size": 30_000_000}},
        {"mimeType": "application/pdf", "filename": "sin-datos.pdf", "body": {"size": 5}},
    ]
    with pytest.raises(MailboxError, match="sin identificador"):
        box.download_attachments("m1", tmp_path / "a")
    del gmail.messages["m1"]["payload"]["parts"][2]
    saved, errors = box.download_attachments("m1", tmp_path / "b")
    assert [path.name for path in saved] == ["FE-2.pdf"] and saved[0].parent == tmp_path / "b"
    assert saved[0].read_bytes() == b"%PDF-inline"
    assert errors == ["enorme.zip: supera los 10 MB"]


def test_gmail_body_uses_the_charset_of_its_part(box, gmail):
    text = "Factura de Peña por 5 pesos"
    gmail.messages["m1"]["payload"]["parts"] = [{
        "mimeType": "text/plain", "filename": "", "body": {"data": b64(text.encode("iso-8859-1"))},
        "headers": [{"name": "Content-Type", "value": 'text/plain; charset="ISO-8859-1"'}],
    }]
    assert box.message("m1").body == text


@pytest.mark.parametrize("charset", ["punycode", "idna", "unicode_escape", "utf-7"])
def test_gmail_body_never_uses_a_codec_that_is_no_mail_charset(charset):
    from mail_invoices.gmail_mailbox import _decoded_text

    data = base64.urlsafe_b64encode(b"a-b" * 1000).decode()
    part = {"headers": [{"name": "Content-Type", "value": f"text/plain; charset={charset}"}], "body": {"data": data}}
    assert _decoded_text(part) == "a-b" * 1000
    part["body"]["data"] = data * 500
    assert len(_decoded_text(part)) < 400_000


def test_gmail_body_with_an_unknown_charset_falls_back_to_utf8(box, gmail):
    gmail.messages["m1"]["payload"]["parts"] = [{
        "mimeType": "text/plain", "filename": "", "body": {"data": b64("Peña".encode())},
        "headers": [{"name": "Content-Type", "value": "text/plain; charset=no-existe"}],
    }]
    assert box.message("m1").body == "Peña"


def test_gmail_move_adds_target_label_removes_inbox_and_verifies(box, gmail):
    data = approved()
    gm_move(box, data)
    assert gmail.moves == [("m1", "Label_2")]
    assert gmail.messages["m1"]["labelIds"] == ["UNREAD", "Label_2"]


def test_gmail_move_keeps_other_user_labels(box, gmail):
    gmail.messages["m1"]["labelIds"] = ["INBOX", "Label_1"]
    gm_move(box, approved())
    assert gmail.messages["m1"]["labelIds"] == ["Label_1", "Label_2"]


def gm_move(box, data):
    from mail_invoices.mailbox import move_registered_message
    move_registered_message(box, data, "Salud", approved=True)


def test_gmail_nothing_moves_without_approval(box, gmail):
    from mail_invoices.mailbox import move_registered_message
    with pytest.raises(ValueError, match="registro verificado"):
        move_registered_message(box, approved(), "Salud", approved=False)
    assert posts(gmail) == []


def test_gmail_unverified_destination_stops(box, gmail):
    gmail.verified_stays = True
    with pytest.raises(LookupError, match="No se pudo verificar el destino; revisa el buzón a mano"):
        gm_move(box, approved())


def test_gmail_missing_label_stops_before_any_request(box, gmail):
    from mail_invoices.mailbox import move_registered_message
    with pytest.raises(LookupError, match="no existe o es ambigua"):
        box.folder("No existe")
    with pytest.raises(LookupError, match="no existe o es ambigua"):
        move_registered_message(box, approved(), "No existe", approved=True)
    assert posts(gmail) == []


def test_gmail_a_move_without_a_confirmed_id_stops(box, gmail, monkeypatch):
    monkeypatch.setattr(gmail, "post_json", lambda url, payload: {})
    with pytest.raises(MailboxError, match="no confirmó"):
        box.move("m1", box.folder("Salud"))


def test_open_mailbox_uses_the_configured_provider(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from mail_invoices import gmail_mailbox, graph_mailbox, mailbox

    seen = []

    @contextmanager
    def graph(settings):
        seen.append("graph")
        yield "graph-box"

    @contextmanager
    def gmail_session(settings):
        seen.append("gmail")
        yield "gmail-box"

    monkeypatch.setattr(graph_mailbox, "open_mailbox", graph)
    monkeypatch.setattr(gmail_mailbox, "open_gmail_mailbox", gmail_session)
    base = MailSettings("00000000-0000-0000-0000-000000000001", tmp_path / "b.xlsx", tmp_path, "Hoja1")
    from dataclasses import replace
    with mailbox.open_mailbox(base) as opened:
        assert opened == "graph-box"
    with mailbox.open_mailbox(replace(base, provider="gmail")) as opened:
        assert opened == "gmail-box"
    assert seen == ["graph", "gmail"]


def test_gmail_login_saves_the_session_only_after_reading_the_account(tmp_path, monkeypatch):
    from mail_invoices import mailbox

    class Creds:
        token = "t"

        def to_json(self):
            return "{}"

    saved = []
    monkeypatch.setattr(gmail_auth, "sign_in", lambda secrets, scope, timeout=None: Creds())
    monkeypatch.setattr(gmb, "gmail_token_path", lambda: tmp_path / "gmail_token.json")
    monkeypatch.setattr(gmail_auth, "save", lambda credentials, path: saved.append(path))
    monkeypatch.setattr(InvoiceGmailClient, "get_json", lambda self, url, params=None: {"emailAddress": "yo@gmail.example"})
    settings = MailSettings("x", tmp_path / "b.xlsx", tmp_path, "Hoja1", provider="gmail", gmail_client_secrets=tmp_path / "s.json")
    assert mailbox.login(settings) == "yo@gmail.example"
    assert saved == [tmp_path / "gmail_token.json"]


def test_gmail_login_translates_google_errors_and_saves_nothing(tmp_path, monkeypatch):
    from mail_invoices import mailbox

    def refuse(*args, **kwargs):
        raise GoogleAuthError("Google concedió permisos distintos de gmail.modify; no se guarda la sesión.")

    monkeypatch.setattr(gmail_auth, "sign_in", refuse)
    monkeypatch.setattr(gmail_auth, "save", lambda *a: pytest.fail("saved"))
    settings = MailSettings("x", tmp_path / "b.xlsx", tmp_path, "Hoja1", provider="gmail", gmail_client_secrets=tmp_path / "s.json")
    with pytest.raises(MailboxError, match="permisos distintos de gmail.modify"):
        mailbox.login(settings)


@pytest.mark.parametrize("profile", [{}, {"emailAddress": ""}, {"emailAddress": 5}, MailboxError("Gmail respondió 500")])
def test_gmail_login_without_a_readable_account_saves_nothing(tmp_path, monkeypatch, profile):
    class Creds:
        token = "t"

        def to_json(self):
            return "{}"

    def get_json(self, url, params=None):
        if isinstance(profile, Exception):
            raise profile
        return profile

    monkeypatch.setattr(gmail_auth, "sign_in", lambda secrets, scope, timeout=None: Creds())
    monkeypatch.setattr(gmb, "gmail_token_path", lambda: tmp_path / "gmail_token.json")
    monkeypatch.setattr(InvoiceGmailClient, "get_json", get_json)
    with pytest.raises(MailboxError):
        gmb.login(tmp_path / "s.json")
    assert not (tmp_path / "gmail_token.json").exists()


# ------------------------------------------------------------------ a message or session that changed


@pytest.mark.parametrize("change,error", [
    (lambda message: message["payload"]["headers"].__setitem__(1, {"name": "Subject", "value": "Otro asunto"}),
     "datos de la conversación cambiaron"),
    (lambda message: message["payload"]["parts"][0]["body"].__setitem__("data", b64(b"Cuerpo editado")),
     "cambió después de revisarlo"),
])
def test_gmail_a_message_that_changed_after_review_is_never_moved(box, gmail, change, error):
    from mail_invoices.mailbox import MessageChanged
    reviewed = approved(body_digest=box.message("m1").body_digest)
    change(gmail.messages["m1"])
    with pytest.raises(MessageChanged, match=error):
        gm_move(box, reviewed)
    assert posts(gmail) == []


def test_gmail_the_reviewed_body_digest_is_stable_and_lets_the_move_through(box, gmail):
    reviewed = approved(body_digest=box.message("m1").body_digest)
    assert box.message("m1").body_digest == reviewed["body_digest"]
    gm_move(box, reviewed)
    assert gmail.moves == [("m1", "Label_2")]


def open_with_session(tmp_path, monkeypatch, token):
    """The real Gmail mailbox over scripted HTTP answers: the labels, then the message."""
    from mail_invoices import mailbox
    scripted = FakeGmail()
    http = Http(Response(payload={"labels": scripted.labels}), Response(payload=scripted.messages["m1"]))
    monkeypatch.setattr(gmb, "gmail_token_path", lambda: tmp_path / "gmail_token.json")
    monkeypatch.setattr(gmail_auth, "silent_token", lambda path, scope: token)
    monkeypatch.setattr(mailbox.httpx, "Client", lambda **kwargs: http)
    return http


def test_gmail_a_missing_or_revoked_session_stops_before_any_request(tmp_path, monkeypatch):
    def revoked(path, scope):
        raise gmail_auth.GoogleSessionError("La sesión de Google venció o fue revocada; ejecuta login.")

    monkeypatch.setattr(gmb, "gmail_token_path", lambda: tmp_path / "gmail_token.json")
    monkeypatch.setattr(gmail_auth, "silent_token", revoked)
    with pytest.raises(MailboxError, match="venció o fue revocada"):
        with gmb.open_gmail_mailbox(None):
            pytest.fail("Mailbox opened")


def test_gmail_a_session_revoked_during_the_batch_stops_before_the_move(tmp_path, monkeypatch):
    calls = []

    def token():
        calls.append(1)
        if len(calls) > 2:  # labels and the message are read; the move would be the third request
            raise gmail_auth.GoogleSessionError("La sesión de Google venció o fue revocada; ejecuta login.")
        return "token"

    http = open_with_session(tmp_path, monkeypatch, token)
    with gmb.open_gmail_mailbox(None) as opened:
        with pytest.raises(MailboxError, match="venció o fue revocada"):
            gm_move(opened, approved())
    assert [request[0] for request in http.requests] == ["GET", "GET"]


# ------------------------------------------------------------------ answers Gmail should never give


def test_a_403_without_readable_reasons_is_not_a_quota_wait():
    gmail_client, http = client(Response(403, payload=None))
    with pytest.raises(MailboxError, match="403"):
        gmail_client.get_json(f"{GMAIL_ROOT}/messages")
    assert len(http.requests) == 1


def test_gmail_candidates_skip_a_message_without_sender_or_subject(box, gmail):
    gmail.messages["m2"] = raw_message("m2", sender="sin direccion")
    gmail.messages["m3"] = raw_message("m3", subject="  ")
    gmail.listed = ["m2", "m3", "m1"]
    assert [candidate.id for candidate in box.candidates(30, date.today())] == ["m1"]


def test_gmail_candidates_start_at_midnight_utc_like_graph(box, gmail):
    box.candidates(30, date(2026, 12, 7))
    assert gmail.requests[0][2]["q"] == f"after:{int(datetime(2026, 11, 7, tzinfo=timezone.utc).timestamp())} has:attachment"


@pytest.mark.parametrize("listed", [["m1"], "m1", [None], [{"id": "m1"}, 3]])
def test_gmail_candidates_stop_on_an_unrecognized_list(box, gmail, listed):
    gmail.listed_raw = listed
    with pytest.raises(MailboxError, match="Respuesta de lista no reconocida"):
        box.candidates(30, date.today())


@pytest.mark.parametrize("date_value", [None, "no-es-fecha", str(10**30)])
def test_gmail_candidates_stop_on_an_unreadable_date(box, gmail, date_value):
    gmail.messages["m1"]["internalDate"] = date_value
    with pytest.raises(MailboxError, match="Fecha de recepción"):
        box.candidates(30, date.today())


def test_gmail_candidates_stop_past_the_scan_limit(box, gmail, monkeypatch):
    monkeypatch.setattr(gmb, "CANDIDATE_SCAN_LIMIT", 2)
    gmail.messages.update({identifier: raw_message(identifier) for identifier in ("m2", "m3")})
    gmail.listed = ["m1", "m2", "m3"]
    with pytest.raises(MailboxError, match="reduce --days"):
        box.candidates(30, date.today())


def test_gmail_candidates_follow_the_pages_and_stop_on_a_bad_page_token(box, gmail, monkeypatch):
    read = gmail.get_json
    pages = iter([{"messages": [{"id": "m1"}], "nextPageToken": "p2"}, {"messages": [], "nextPageToken": 7}])
    monkeypatch.setattr(gmail, "get_json", lambda url, params=None: next(pages) if url.endswith("/messages") else read(url, params))
    with pytest.raises(MailboxError, match="Enlace de página"):
        box.candidates(30, date.today())


@pytest.mark.parametrize("entry,error", [({}, "Falta identificador"), ({"id": ""}, "Falta identificador")])
def test_gmail_a_listed_entry_without_id_stops(box, gmail, entry, error):
    gmail.listed_raw = [entry]
    with pytest.raises(MailboxError, match=error):
        box.candidates(30, date.today())


@pytest.mark.parametrize("call", [
    lambda box, tmp_path: box.candidates(30, date.today()),
    lambda box, tmp_path: box.message("m1"),
    lambda box, tmp_path: box.folder_of("m1"),
    lambda box, tmp_path: box.download_attachments("m1", tmp_path),
])
def test_gmail_an_answer_about_another_message_stops(box, gmail, tmp_path, call):
    gmail.messages["m1"]["id"] = "otro"
    with pytest.raises(LookupError, match="Gmail devolvió otro correo"):
        call(box, tmp_path)


def test_gmail_folder_of_stops_on_errors_other_than_not_found(box, gmail, monkeypatch):
    def failing(url, params=None):
        raise MailboxError("Gmail respondió 500", status=500)

    monkeypatch.setattr(gmail, "get_json", failing)
    with pytest.raises(MailboxError, match="500"):
        box.folder_of("m1")


@pytest.mark.parametrize("labels", ["INBOX", ["INBOX", 3]])
def test_gmail_unrecognized_message_labels_stop(box, gmail, labels):
    gmail.messages["m1"]["labelIds"] = labels
    with pytest.raises(MailboxError, match="Etiquetas del mensaje"):
        box.message("m1")


@pytest.mark.parametrize("labels,error", [
    ("no-lista", "Respuesta de etiquetas"),
    ([{"id": "Label_1", "name": " ", "type": "user"}], "sin nombre reconocible"),
    ([{"id": "Label_1", "name": "Salud", "type": "user"}, {"id": "Label_2", "name": "Salud ", "type": "user"}],
     "ambiguas"),
])
def test_gmail_unrecognized_or_ambiguous_labels_stop(box, gmail, labels, error):
    gmail.labels = labels
    with pytest.raises((MailboxError, LookupError), match=error):
        box.folders()


@pytest.mark.parametrize("data", [5, "a"])
def test_gmail_undecodable_content_stops(box, gmail, data):
    gmail.messages["m1"]["payload"]["parts"][0]["body"]["data"] = data
    with pytest.raises(MailboxError, match="Contenido de Gmail no reconocido"):
        box.message("m1")


def test_gmail_html_only_body_drops_the_tags_and_ignores_unreadable_parts(box, gmail):
    gmail.messages["m1"]["payload"]["parts"] = [
        "no es una parte",
        {"mimeType": "text/html", "filename": "", "body": {"data": b64(b"<p>Factura <b>FE-1</b></p>")}},
    ]
    assert box.message("m1").body == "Factura FE-1"


def test_gmail_html_body_drops_styles_and_scripts_and_decodes_entities(box, gmail):
    html = (
        "<html><head><title>Aviso</title><style>p { color: red; }</style></head>"
        "<body><script>var x = 1;</script><p>Factura de Pe&ntilde;a&nbsp;por $5&#46;000</p></body></html>"
    )
    gmail.messages["m1"]["payload"]["parts"] = [
        {"mimeType": "text/html", "filename": "", "body": {"data": b64(html.encode())}},
    ]
    assert box.message("m1").body == "Factura de Peña por $5.000"


def test_gmail_an_empty_attachment_is_reported_and_the_rest_is_kept(box, gmail, tmp_path):
    gmail.messages["m1"]["payload"]["parts"].insert(
        1, {"mimeType": "application/pdf", "filename": "vacio.pdf", "body": {"size": 0}},
    )
    saved, errors = box.download_attachments("m1", tmp_path)
    assert [path.name for path in saved] == ["FE-1.pdf"]
    assert errors == ["vacio.pdf: el archivo está vacío", "enorme.zip: supera los 10 MB"]


def test_gmail_an_attachment_too_large_once_decoded_is_reported(box, gmail, tmp_path, monkeypatch):
    monkeypatch.setattr(gmb, "MAX_FILE_BYTES", 4)
    gmail.messages["m1"]["payload"]["parts"][1]["body"]["size"] = 4
    saved, errors = box.download_attachments("m1", tmp_path)
    assert saved == [] and errors[0].startswith("FE-1.pdf: ") and len(errors) == 2
