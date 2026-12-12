from __future__ import annotations

import base64
import json
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import unquote, urlparse

import pytest

from builders import file_imported
from monthly_close import gmail_client
from shared import gmail_auth
from monthly_close import main as app
from monthly_close.extraction import Mail
from monthly_close.gmail_client import GmailClient, GmailError, validate_gmail_url
from monthly_close.gmail_reader import GmailSourceReader
from monthly_close.domain import UNVERIFIED_NOTE
from monthly_close.graph_client import GraphError, validate_graph_url
from monthly_close.graph_reader import GraphSourceReader
from monthly_close.mailboxes import has_graph, load_mailboxes, primary_mailbox
from monthly_close.outlook import UNREADABLE_SUBJECT, Candidate, OutlookError
from monthly_close.source_reader import parse_source
from monthly_close.store import Store
from tests.local_config import write_close_settings

SENDER = "avisos@example.test"
CLIENT_ID = "11111111-2222-3333-4444-555555555555"
GRAPH = "https://graph.microsoft.com/v1.0"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
BOGOTA = datetime(2026, 11, 1, 5, tzinfo=timezone.utc)  # 2026-11-01 00:00 in Bogota


def mime(identifier: str, received: str, amount: str = "$ 1.234,56", subject: str = "Compra Tienda") -> bytes:
    message = EmailMessage()
    message["Authentication-Results"] = "mx.test; dmarc=pass header.from=example.test"
    message["Received"] = "from sender.test by mx.test; " + received
    message["From"] = f"Avisos <{SENDER}>"
    message["To"] = "persona@example.test"
    message["Date"] = received
    message["Message-ID"] = f"<{identifier}@example.test>"
    message["Subject"] = subject
    message.set_content(f"Compraste en Tienda {amount}.")
    return message.as_bytes()


# ---------------------------------------------------------------- configuration


def graph_settings(**updates) -> dict:
    settings = {
        "ollama_url": "http://127.0.0.1:11434", "ollama_model": "local-test",
        "graph_client_id": CLIENT_ID, "max_messages": 50, "folder_scan_verified": True,
    }
    settings.update(updates)
    return settings


GMAIL_BOX = {"name": "titular2", "provider": "gmail", "owner": "titular2", "verified": True}
OUTLOOK_BOX = {"name": "titular1", "provider": "graph", "owner": "titular1"}


def test_without_a_mailbox_list_only_first_members_outlook_is_read_with_its_existing_session():
    [box] = load_mailboxes(graph_settings())
    # The origin and session file of existing installations must not change.
    assert (box.provider, box.owner, box.origin, box.token_cache) == (
        "graph", "titular1", "outlook.live.com", "graph_token_cache.bin",
    )
    assert box.verified


def test_gmail_mailbox_defaults_keep_its_own_identifiers_and_files():
    boxes = load_mailboxes(graph_settings(mailboxes=[OUTLOOK_BOX, GMAIL_BOX]))
    outlook, gmail = boxes
    assert primary_mailbox(boxes) is outlook and outlook.token_cache == "graph_token_cache.bin"
    assert (gmail.origin, gmail.token_cache, gmail.client_secrets) == (
        "mail.google.com", "gmail_token_titular2.json", "gmail_client_secret.json",
    )


@pytest.mark.parametrize("boxes,message", [
    ([OUTLOOK_BOX, {**GMAIL_BOX, "origin": "outlook.live.com"}], "origin"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "name": "titular1"}], "name"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "token_cache": "graph_token_cache.bin"}], "token_cache"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "token_cache": "..\\fuera.json"}], "token_cache"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "client_secrets": "C:/x.json"}], "client_secrets"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "provider": "imap"}], "provider"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "owner": "otra"}], "Titular"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "verified": "si"}], "verified"),
    ([OUTLOOK_BOX, {**GMAIL_BOX, "password": "x"}], "admite solo"),
    ([{**OUTLOOK_BOX, "verified": True}], "folder_scan_verified"),
    ([], "1 a 5"),
])
def test_invalid_mailbox_lists_are_rejected(boxes, message):
    with pytest.raises(ValueError, match=message):
        load_mailboxes(graph_settings(mailboxes=boxes))


def test_primary_mailbox_is_first_members_outlook_when_present():
    gmail, outlook = load_mailboxes(graph_settings(mailboxes=[
        {**GMAIL_BOX, "name": "personal", "owner": "titular1"}, OUTLOOK_BOX,
    ]))
    assert primary_mailbox([gmail, outlook]) is outlook


def test_primary_mailbox_is_first_members_first_box_without_outlook():
    other, first, second = load_mailboxes(graph_settings(mailboxes=[
        GMAIL_BOX, {**GMAIL_BOX, "name": "uno", "owner": "titular1", "origin": "mail.google.com/uno"},
        {**GMAIL_BOX, "name": "dos", "owner": "titular1", "origin": "mail.google.com/dos"},
    ]))
    assert primary_mailbox([other, first, second]) is first
    with pytest.raises(ValueError, match="Falta un buzón del primer titular en mailboxes."):
        primary_mailbox([other])


def test_has_graph_tells_whether_any_mailbox_is_outlook():
    assert has_graph(load_mailboxes(graph_settings(mailboxes=[OUTLOOK_BOX, GMAIL_BOX])))
    assert not has_graph(load_mailboxes(graph_settings(mailboxes=[{**GMAIL_BOX, "owner": "titular1"}])))


GMAIL_ONLY = {"mailboxes": [{**GMAIL_BOX, "name": "personal", "owner": "titular1"}]}


def test_runtime_without_outlook_does_not_require_graph_client_id(tmp_path):
    for client_id in (None, "00000000-0000-0000-0000-000000000000"):
        settings = graph_settings(**GMAIL_ONLY)
        del settings["graph_client_id"]
        if client_id:
            settings["graph_client_id"] = client_id
        write_close_settings(settings)
        assert app.runtime()["mailboxes"] == GMAIL_ONLY["mailboxes"]


def test_runtime_with_outlook_still_requires_graph_client_id(tmp_path):
    for settings in (
        {key: value for key, value in graph_settings().items() if key != "graph_client_id"},
        graph_settings(mailboxes=[OUTLOOK_BOX, GMAIL_BOX], graph_client_id=None),
    ):
        write_close_settings(settings)
        with pytest.raises(ValueError, match="microsoft.client_id"):
            app.runtime()


def test_runtime_requires_a_mailbox_of_the_first_member(tmp_path):
    write_close_settings(graph_settings(mailboxes=[GMAIL_BOX]))
    with pytest.raises(ValueError, match="Falta un buzón del primer titular en mailboxes."):
        app.runtime()


def test_mailbox_aliases_replace_the_step_zero_accounts_for_that_owner(preferences):
    [_, gmail] = load_mailboxes(graph_settings(mailboxes=[
        OUTLOOK_BOX, {**GMAIL_BOX, "accounts": ["Tarjeta M"], "excluded_accounts": []},
    ]))
    own = gmail.preferences(preferences)
    assert own.accounts == ["Tarjeta M"] and own.excluded_accounts == []
    assert own.approved_senders == preferences.approved_senders


# ---------------------------------------------------------------- Graph delta


def row(identifier: str, received: str, sender: str = SENDER) -> dict:
    return {
        "id": identifier, "subject": "Compra Tienda", "receivedDateTime": received,
        "from": {"emailAddress": {"address": sender}},
    }


class DeltaGraph:
    """Scripted Graph with one inbox and only the routes the incremental walk uses."""

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.changes: list[dict] = []
        self.rounds = 0
        self.expired = False
        self.requests: list[str] = []
        self.raw: dict[str, bytes] = {}
        self.closed = False
        self.searches: list[dict | None] = []
        self.searchable: set[str] = set()

    def get_json(self, url: str, params: dict | None = None) -> dict:
        validate_graph_url(url)
        self.requests.append(url)
        if urlparse(url).path == "/v1.0/me/messages":  # search used to retry the review queue
            self.searches.append(params)
            return {"value": [message for message in self.messages if message["id"] in self.searchable]}
        path = urlparse(url).path.removeprefix("/v1.0/me/mailFolders").strip("/")
        if not path:
            return {"value": [
                {"id": name, "displayName": label, "childFolderCount": 0}
                for name, label in (
                    ("inbox", "Bandeja de entrada"), ("junk", "Correo no deseado"),
                    ("deleted", "Elementos eliminados"), ("din", "Dinero"),
                )
            ]}
        folder, *rest = path.split("/")
        if not rest:  # well-known folders are fetched by name
            folder = {"junkemail": "junk", "deleteditems": "deleted"}.get(folder, folder)
            return {"id": folder, "displayName": folder, "childFolderCount": 0}
        assert rest == ["messages", "delta"]
        if folder != "inbox":
            return {"value": [], "@odata.deltaLink": f"{GRAPH}/me/mailFolders/{folder}/messages/delta?t=0"}
        second_page = "page=2" in url
        if "t=" in url or "src=changes" in url:
            if self.expired and not second_page:
                raise GraphError("Graph respondio 400", 400, "syncStateNotFound")
            source, values = "changes", self.changes
        else:
            # Only the first request carries the query; links already encode it.
            assert params == (None if second_page else {"$select": "id,subject,from,receivedDateTime"})
            source, values = "messages", self.messages
        if not second_page and len(values) > 1:
            return {
                "value": values[:1],
                "@odata.nextLink": f"{GRAPH}/me/mailFolders/inbox/messages/delta?src={source}&page=2",
            }
        self.rounds += 1
        return {
            "value": values[1:] if "page=2" in url else values,
            "@odata.deltaLink": f"{GRAPH}/me/mailFolders/inbox/messages/delta?t={self.rounds}",
        }

    def get_bytes(self, url: str) -> bytes:
        validate_graph_url(url)
        return self.raw[unquote(urlparse(url).path.split("/")[-2])]

    def close(self) -> None:
        self.closed = True


def walk(reader, state: dict, visit=lambda candidate: None, limit: int = 50):
    saved: dict[str, str] = {}
    reports = reader.walk_changes(state, BOGOTA, limit, visit, saved.__setitem__)
    return reports, saved


def test_first_delta_round_lists_the_folder_and_saves_its_link_after_visiting():
    box = DeltaGraph()
    box.messages = [
        row("new", "2026-11-13T10:00:00Z"), row("old", "2026-10-31T10:00:00Z"),
        row("other", "2026-11-12T10:00:00Z", sender="otro@example.test"),
    ]
    visited = []
    reports, saved = walk(GraphSourceReader(box, [SENDER]), {}, lambda c: visited.append(c.item_id))
    assert visited == ["new"]  # before the start date and unauthorized senders are not visited
    assert saved["inbox"].endswith("t=1") and set(saved) == {"inbox", "junk", "deleted", "din"}
    assert reports[0] == {
        "folder": "Bandeja de entrada", "rows": 2, "authorized": 1, "incremental": True, "initial": True,
    }


def test_next_delta_round_reads_only_changes_and_ignores_removed_messages():
    box = DeltaGraph()
    box.changes = [row("later", "2026-11-14T10:00:00Z"), {"id": "gone", "@removed": {"reason": "deleted"}}]
    visited = []
    state = {"inbox": f"{GRAPH}/me/mailFolders/inbox/messages/delta?t=7"}
    reports, saved = walk(GraphSourceReader(box, [SENDER]), state, lambda c: visited.append(c.item_id))
    assert visited == ["later"] and "initial" not in reports[0]
    assert state["inbox"] in box.requests


def test_an_expired_delta_link_synchronises_that_folder_again():
    box = DeltaGraph()
    box.expired = True
    box.messages = [row("new", "2026-11-13T10:00:00Z")]
    visited = []
    reports, saved = walk(
        GraphSourceReader(box, [SENDER]), {"inbox": f"{GRAPH}/me/mailFolders/inbox/messages/delta?t=7"},
        lambda c: visited.append(c.item_id),
    )
    assert visited == ["new"] and reports[0]["initial"] and saved["inbox"].endswith("t=1")


def test_other_graph_errors_stop_and_a_failed_visit_keeps_the_previous_link():
    box = DeltaGraph()
    box.messages = [row("new", "2026-11-13T10:00:00Z")]

    def fail(candidate):
        raise OutlookError("detenido")

    saved: dict[str, str] = {}
    with pytest.raises(OutlookError):
        GraphSourceReader(box, [SENDER]).walk_changes({}, BOGOTA, 50, fail, saved.__setitem__)
    assert "inbox" not in saved

    class Broken(DeltaGraph):
        def get_json(self, url, params=None):
            if "t=" in url:
                raise GraphError("Graph respondio 503", 503, "")
            return super().get_json(url, params)

    with pytest.raises(GraphError):
        walk(GraphSourceReader(Broken(), [SENDER]), {"inbox": f"{GRAPH}/me/mailFolders/inbox/messages/delta?t=7"})


def test_delta_row_limit_is_an_error_not_a_silent_partial_scan():
    box = DeltaGraph()
    box.messages = [row("a", "2026-11-13T10:00:00Z"), row("b", "2026-11-12T10:00:00Z")]
    with pytest.raises(OutlookError, match="Limite total"):
        walk(GraphSourceReader(box, [SENDER]), {}, limit=1)


def test_delta_answers_without_a_usable_link_stop():
    class NoLink(DeltaGraph):
        def get_json(self, url, params=None):
            data = super().get_json(url, params)
            if "messages/delta" in url:
                data.pop("@odata.deltaLink", None)
            return data

    with pytest.raises(GraphError, match="enlace"):
        walk(GraphSourceReader(NoLink(), [SENDER]), {})


# ---------------------------------------------------------------- Gmail


def encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class FakeGmail:
    """Scripted Gmail API: list, metadata, raw source, history and profile."""

    def __init__(self) -> None:
        self.messages: dict[str, dict] = {}
        self.listed: list[str] = []
        self.history: list[str] | None = []
        self.history_id = "900"
        self.queries: list[dict] = []
        self.raw_reads: list[str] = []
        self.closed = False

    def add(self, identifier: str, received: datetime, sender: str = SENDER, labels=("INBOX",), raw=None) -> None:
        self.messages[identifier] = {
            "id": identifier, "labelIds": list(labels), "internalDate": str(int(received.timestamp() * 1000)),
            "payload": {"headers": [
                {"name": "From", "value": f"Avisos <{sender}>"}, {"name": "Subject", "value": "Compra Tienda"},
            ]},
            "raw": encoded(raw if raw is not None else mime(identifier, received.strftime("%a, %d %b %Y %H:%M:%S +0000"))),
        }
        self.listed.append(identifier)

    def get_json(self, url: str, params: dict | None = None) -> dict:
        validate_gmail_url(url)
        path = urlparse(url).path.removeprefix("/gmail/v1/users/me/")
        params = params or {}
        if path == "profile":
            return {"emailAddress": "persona@example.test", "historyId": self.history_id}
        if path == "messages":
            self.queries.append(params)
            return {"messages": [{"id": item, "threadId": "t"} for item in self.listed]}
        if path == "history":
            if self.history is None:
                raise GmailError("Gmail respondio 404", 404, "404")
            return {"history": [{"messagesAdded": [{"message": {"id": item}}]} for item in self.history],
                    "historyId": "950"}
        identifier = unquote(path.removeprefix("messages/"))
        if identifier not in self.messages:
            raise GmailError("Gmail respondio 404", 404, "404")
        message = self.messages[identifier]
        if params.get("format") == "raw":
            self.raw_reads.append(identifier)
            return {"id": identifier, "raw": message["raw"]}
        assert params == {"format": "metadata", "metadataHeaders": ["From", "Subject"]}
        return {key: value for key, value in message.items() if key != "raw"}

    def close(self) -> None:
        self.closed = True


def gmail_box() -> FakeGmail:
    box = FakeGmail()
    box.add("g1", datetime(2026, 11, 13, 15, tzinfo=timezone.utc))
    box.add("g2", datetime(2026, 11, 12, 15, tzinfo=timezone.utc), sender="otro@example.test")
    box.add("sent", datetime(2026, 11, 11, 15, tzinfo=timezone.utc), labels=("SENT",))
    box.add("old", datetime(2026, 10, 20, 15, tzinfo=timezone.utc))
    return box


def test_gmail_lists_exact_senders_with_spam_and_trash_and_reads_only_authorized_notices():
    box = gmail_box()
    visited = []
    reader = GmailSourceReader(box, [SENDER])
    reports, saved = walk(reader, {}, lambda c: visited.append(c.item_id))
    query = box.queries[0]
    assert query["q"].startswith(f'from:("{SENDER}") after:') and query["includeSpamTrash"] == "true"
    assert visited == ["g1"] and saved == {"history": "900"}
    assert reports == [{"folder": "Gmail", "rows": 3, "authorized": 1, "incremental": True, "initial": True}]
    assert box.raw_reads == []  # listing never opens a message
    mail = reader.read(Candidate("g1", SENDER, "Compra Tienda"))
    assert mail.sender == SENDER and "Compraste en Tienda" in mail.body and box.raw_reads == ["g1"]


def test_gmail_pilot_candidate_is_the_newest_authorized_notice():
    box = gmail_box()  # g1 is the newest from the approved sender; g2 is from another sender
    box.add("newest-other", datetime(2026, 11, 20, 15, tzinfo=timezone.utc), sender="otro@example.test")
    box.add("newest-own", datetime(2026, 11, 21, 15, tzinfo=timezone.utc), labels=("SENT",))
    reader = GmailSourceReader(box, [SENDER])
    candidate = reader.candidate()
    assert (candidate.item_id, candidate.sender) == ("g1", SENDER)
    assert reader.read(candidate).sender == SENDER
    assert "after:" not in box.queries[0]["q"] and box.queries[0]["includeSpamTrash"] == "true"


def test_gmail_pilot_without_authorized_notice_stops():
    box = FakeGmail()
    box.add("x", datetime(2026, 11, 13, 15, tzinfo=timezone.utc), sender="otro@example.test")
    with pytest.raises(OutlookError, match="No hay avisos de remitentes autorizados"):
        GmailSourceReader(box, [SENDER]).candidate()
    with pytest.raises(OutlookError, match="No hay avisos de remitentes autorizados"):
        GmailSourceReader(FakeGmail(), [SENDER]).candidate()


def test_gmail_pilot_looks_only_at_the_most_recent_messages():
    box = FakeGmail()
    box.add("a", datetime(2026, 11, 13, 15, tzinfo=timezone.utc), sender="otro@example.test")
    reader = GmailSourceReader(box, [SENDER])
    reader.pilot_window = 1
    box.add("b", datetime(2026, 11, 12, 15, tzinfo=timezone.utc))
    with pytest.raises(OutlookError, match="No hay avisos de remitentes autorizados entre los 1 más recientes"):
        reader.candidate()
    assert box.queries[-1]["maxResults"] == 1  # asks Gmail for the window, not a full page


def test_pilot_uses_the_first_members_gmail_without_outlook(tmp_path, preferences, monkeypatch, capsys):
    gmail = gmail_box()
    monkeypatch.setattr(app.gmail_client, "silent_token", lambda path: (lambda: "t"))
    monkeypatch.setattr(app, "GmailClient", lambda token: gmail)
    monkeypatch.setattr(app, "GraphClient", lambda *args: pytest.fail("no Outlook without an Outlook mailbox"))
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    settings = graph_settings(mailboxes=[{**GMAIL_BOX, "name": "personal", "owner": "titular1"}])
    del settings["graph_client_id"]
    app.run_pilot(store, tmp_path, settings, read_only=True)
    assert "Piloto: 1 aviso autorizado validado" in capsys.readouterr().out
    assert gmail.closed and gmail.raw_reads == ["g1"]


def test_gmail_message_identity_is_hashed_with_its_own_origin():
    box = gmail_box()
    reader = GmailSourceReader(box, [SENDER])
    walk(reader, {})
    gmail_id = reader.read(Candidate("g1", SENDER, "Compra Tienda")).id
    other = GmailSourceReader(box, [SENDER], origin="outlook.live.com")
    assert gmail_id != other.read(Candidate("g1", SENDER, "Compra Tienda")).id


def test_gmail_history_reads_only_added_messages_and_saves_the_newest_id():
    box = gmail_box()
    box.add("g3", datetime(2026, 11, 14, 15, tzinfo=timezone.utc))
    box.history = ["g3", "deleted-meanwhile"]
    visited = []
    reports, saved = walk(GmailSourceReader(box, [SENDER]), {"history": "900"}, lambda c: visited.append(c.item_id))
    assert visited == ["g3"] and saved == {"history": "950"} and box.queries == []
    assert "initial" not in reports[0]


def test_expired_gmail_history_falls_back_to_a_full_listing():
    box = gmail_box()
    box.history = None
    visited = []
    reports, saved = walk(GmailSourceReader(box, [SENDER]), {"history": "1"}, lambda c: visited.append(c.item_id))
    assert visited == ["g1"] and reports[0]["initial"] and saved == {"history": "900"}


def test_gmail_full_walk_is_newest_first_and_stops_when_asked():
    box = gmail_box()
    box.add("g0", datetime(2026, 11, 2, 15, tzinfo=timezone.utc))
    visited = []

    def visit(candidate):
        visited.append(candidate.item_id)
        return False

    [report] = GmailSourceReader(box, [SENDER]).walk_folders(50, visit, since=BOGOTA)
    assert visited == ["g1"] and report["stopped_before_start"]
    assert "after:" in box.queries[0]["q"]


@pytest.mark.parametrize("senders", [[], ["no-es-correo"], ['a"b@example.test'], ["a)b@example.test"]])
def test_gmail_reader_requires_exact_quotable_senders(senders):
    with pytest.raises(ValueError):
        GmailSourceReader(FakeGmail(), senders)


def test_gmail_source_with_another_sender_or_invalid_encoding_stops():
    box = FakeGmail()
    box.add("x", datetime(2026, 11, 13, 15, tzinfo=timezone.utc), raw=b"\xff\xfe")
    with pytest.raises(OutlookError, match="UTF-8"):
        GmailSourceReader(box, [SENDER]).read(Candidate("x", SENDER, "Compra Tienda"))
    box.add("y", datetime(2026, 11, 13, 15, tzinfo=timezone.utc))
    with pytest.raises(OutlookError, match="remitente"):
        GmailSourceReader(box, [SENDER, "otro@example.test"]).read(Candidate("y", "otro@example.test", "Compra Tienda"))


@pytest.mark.parametrize("url", [
    "https://evil.example/gmail/v1/users/me/messages",
    "http://gmail.googleapis.com/gmail/v1/users/me/messages",
    "https://gmail.googleapis.com.evil.example/gmail/v1/users/me/messages",
    "https://gmail.googleapis.com/gmail/v1/users/otra@example.test/messages",
    "https://gmail.googleapis.com/gmail/v1/users/me/../otra@example.test/messages",
    "https://graph.microsoft.com/v1.0/me/messages",
])
def test_gmail_token_is_never_sent_outside_the_gmail_api(url):
    sent = []

    class Http:
        def get(self, *args, **kwargs):
            sent.append(args)

        def close(self):
            pass

    with pytest.raises(GmailError, match="Solo se permite la API de Gmail"):
        GmailClient(lambda: "token", http=Http()).get_json(url)
    assert sent == []


class Answer:
    def __init__(self, status: int, payload: dict | None = None, headers: dict | None = None) -> None:
        self.status_code, self._payload, self.headers = status, payload or {}, headers or {}

    def json(self):
        return self._payload


class Answers:
    def __init__(self, *answers: Answer) -> None:
        self.answers, self.requests = list(answers), 0

    def get(self, url, params=None, headers=None):
        self.requests += 1
        return self.answers.pop(0)

    def close(self):
        pass


QUOTA = Answer(403, {"error": {
    "code": 403, "message": "Quota exceeded for quota metric 'Queries' and limit 'Units per minute per user'.",
    "errors": [{"reason": "rateLimitExceeded"}],
}})
PROFILE = "https://gmail.googleapis.com/gmail/v1/users/me/profile"


def test_gmail_waits_out_its_per_minute_quota_and_says_so():
    sleeps, told = [], []
    http = Answers(QUOTA, Answer(429), Answer(200, {"historyId": "1"}))
    client = GmailClient(lambda: "token", http=http, sleep=sleeps.append)
    client.on_wait = told.append
    assert client.get_json(PROFILE) == {"historyId": "1"}
    assert sleeps == told == [15.0, 30.0]

    http = Answers(*[QUOTA] * 5)
    with pytest.raises(GmailError, match="403"):
        GmailClient(lambda: "token", http=http, sleep=lambda seconds: None).get_json(PROFILE)
    assert http.requests == 5  # four waits of the minute's quota, then it stops


def test_a_gmail_permission_refusal_is_never_repeated():
    denied = Answer(403, {"error": {"code": 403, "message": "Request had insufficient authentication scopes.",
                                     "errors": [{"reason": "insufficientPermissions"}]}})
    http = Answers(denied)
    with pytest.raises(GmailError, match="insufficient"):
        GmailClient(lambda: "token", http=http, sleep=lambda seconds: pytest.fail("no wait")).get_json(PROFILE)
    assert http.requests == 1


def test_gmail_session_is_required_and_only_read_only_scopes_are_kept(tmp_path):
    with pytest.raises(GmailError, match="login"):
        gmail_client.silent_token(tmp_path / "gmail_token_titular2.json")

    class Credentials:
        granted_scopes = ["https://www.googleapis.com/auth/gmail.readonly", "https://mail.google.com/"]
        scopes = granted_scopes

    with pytest.raises(gmail_auth.GoogleAuthError, match="gmail.readonly"):
        gmail_auth._only_scope(Credentials(), gmail_auth.READONLY)
    Credentials.granted_scopes = [gmail_auth.READONLY]
    gmail_auth._only_scope(Credentials(), gmail_auth.READONLY)


def test_login_with_a_gmail_mailbox_uses_its_client_and_session_files(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        gmail_client, "interactive_login", lambda *args, **kwargs: calls.append((args, kwargs)) or "persona@example.test",
    )
    message = app.login(tmp_path, graph_settings(mailboxes=[OUTLOOK_BOX, {**GMAIL_BOX, "address": "Persona@Example.test"}]), "titular2")
    # The new session must belong to the configured account.
    assert calls == [(
        (tmp_path / "gmail_client_secret.json", tmp_path / "gmail_token_titular2.json"),
        {"expected": "persona@example.test"},
    )]
    assert "solo lectura de Gmail" in message
    with pytest.raises(ValueError, match="no configurado"):
        app.login(tmp_path, graph_settings(), "titular2")


# ---------------------------------------------------------------- store


def insert_imported(
    store: Store, owner: str, day: str, amount: int, legacy: str = "x",
    kind: str = "purchase", category: str = "Compras",
) -> str:
    """A movement as the one-off import of a member's exported files left it."""
    identifier = f"{owner}:{day}:{amount}:{legacy}"
    file_imported(store, [{
        "id": identifier, "message_id": f"{owner}-import:{day}:{amount}:{legacy}", "owner": owner,
        "day": day, "merchant": "Comercio del archivo", "account": "TC *0001", "amount_minor": amount,
        "currency": "COP", "category": category, "kind": kind, "decision": "family",
        "reason": "importado", "note": "Nota del titular",
    }])
    return identifier


def sources(store: Store) -> dict[str, str]:
    """Which notice (or file) each movement comes from."""
    with store.connect() as db:
        return {row["id"]: row["message_id"] for row in db.execute("SELECT id, message_id FROM transactions")}


def event(identifier: str, day: str, amount: int) -> dict:
    return {
        "id": identifier, "message_id": "m-" + identifier, "day": day, "merchant": "Tienda", "account": "Tarjeta A",
        "amount_minor": amount, "currency": "COP", "category": "Compras", "kind": "purchase",
        "decision": None, "reason": "Propuesta",
    }


def test_a_notice_completes_its_only_file_twin_and_flags_several_without_deciding_them(
    tmp_path, preferences,
):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    store.add_rule("TIENDA", "Compras", "personal")
    twin = insert_imported(store, "titular2", "2026-11-05", 123456)
    first, second = (insert_imported(store, "titular2", "2026-11-07", 500, legacy) for legacy in "ab")
    store.import_message("m-a", [
        {**event("a", "2026-11-05", 123456), "time": "10:15"}, event("b", "2026-11-05", 999),
    ], owner="titular2")
    store.import_message("m-c", [event("c", "2026-11-05", 123456)])
    store.import_message("m-d", [event("d", "2026-11-07", 500)], owner="titular2")
    rows = {row["id"]: row for row in store.state()["transactions"]}
    source = sources(store)

    # The notice becomes the source of their movement: its fields, their decision and note.
    assert "a" not in rows
    completed = rows[twin]
    assert (source[twin], completed["merchant"], completed["account"], completed["time"]) == (
        "m-a", "Tienda", "Tarjeta A", "10:15",
    )
    assert (completed["decision"], completed["category"], completed["note"]) == ("family", "Compras", "Nota del titular")
    assert rows["b"]["owner"] == "titular2" and rows["b"]["decision"] == "personal"  # no twin: the rule decides
    assert rows["c"]["owner"] == "titular1" and rows["c"]["note"] is None  # another owner's file movement
    # Several twins: a person compares them; no rule decides it and both stay from the file.
    assert rows["d"]["decision"] is None and rows["d"]["note"].startswith("Posible duplicado de 2 movimientos")
    assert source[first].startswith("titular2-import:") and source[second].startswith("titular2-import:")
    with store.connect() as db:
        audit = dict(db.execute(
            "SELECT action, target FROM audit WHERE action LIKE 'mailbox-%' ORDER BY id",
        ).fetchall())
        previous = db.execute("SELECT value FROM audit WHERE action='mailbox-complete-previous'").fetchone()[0]
    assert audit == {
        "mailbox-complete-file-import": twin, "mailbox-complete-previous": twin, "mailbox-possible-duplicate": "d",
    }
    assert json.loads(previous) == {
        "message_id": "titular2-import:2026-11-05:123456:x", "merchant": "Comercio del archivo",
        "account": "TC *0001", "time": None,
    }


def test_an_unverified_notice_comes_in_apart_and_rules_leave_it(tmp_path, preferences):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    twin = insert_imported(store, "titular2", "2026-11-05", 123456)
    for legacy in "ab":
        insert_imported(store, "titular2", "2026-11-07", 500, legacy)
    store.import_message("m-x", [
        {**event(name, day, amount), "note": UNVERIFIED_NOTE}
        for name, day, amount in (("a", "2026-11-05", 123456), ("b", "2026-11-06", 999), ("d", "2026-11-07", 500))
    ], owner="titular2")
    store.add_rule("TIENDA", "Compras", "personal")
    rows = {row["id"]: row for row in store.state()["transactions"]}
    # The movement already decided stays as it was, and the notice waits next to it.
    assert (rows[twin]["decision"], rows[twin]["merchant"], rows[twin]["note"]) == (
        "family", "Comercio del archivo", "Nota del titular",
    )
    assert rows["a"]["decision"] is None and rows["a"]["note"].startswith("Posible duplicado de 1 movimiento importado")
    assert rows["a"]["note"].endswith(UNVERIFIED_NOTE)
    store.import_message("m-real", [event("real", "2026-11-05", 123456)], owner="titular2")
    assert sources(store)[twin] == "m-real"  # the genuine notice still completes it
    assert (rows["b"]["decision"], rows["b"]["note"]) == (None, UNVERIFIED_NOTE)
    assert rows["d"]["note"].startswith("Posible duplicado de 2") and rows["d"]["note"].endswith(UNVERIFIED_NOTE)


def test_a_notice_only_completes_a_file_movement_of_its_own_kind(tmp_path, preferences):
    """A purchase and the payment to the card for the same value on the same day are not copies."""
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    bought = insert_imported(store, "titular2", "2026-08-30", 700, "buy")
    paid = insert_imported(store, "titular2", "2026-08-30", 700, "pay", kind="card_payment")
    vague = insert_imported(store, "titular2", "2026-09-01", 800, "vague", kind="unknown")
    other = insert_imported(store, "titular2", "2026-09-02", 900, "income", kind="income")
    for message, day, amount, kind in (
        ("m-pay", "2026-08-30", 700, "card_payment"), ("m-buy", "2026-08-30", 700, "purchase"),
        ("m-vague", "2026-09-01", 800, "purchase"), ("m-cross", "2026-09-02", 900, "purchase"),
    ):
        store.import_message(message, [{**event(message, day, amount), "kind": kind}], owner="titular2")
    source = sources(store)
    assert (source[bought], source[paid], source[vague]) == ("m-buy", "m-pay", "m-vague")
    # Another kind: never completed and never a silent new movement; a person compares them.
    assert source[other].startswith("titular2-import:")
    crossed = next(row for row in store.state()["transactions"] if row["id"] == "m-cross")
    assert crossed["decision"] is None and crossed["note"].startswith("Posible duplicado de 1 movimiento importado del")


def test_the_hour_tells_apart_two_file_movements_of_the_same_kind(tmp_path, preferences):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    early, late = (insert_imported(store, "titular2", "2026-09-13", 500, legacy) for legacy in ("a", "b"))
    with store.connect() as db:
        db.execute("UPDATE transactions SET time='12:25' WHERE id=?", (early,))
        db.execute("UPDATE transactions SET time='15:54' WHERE id=?", (late,))
    for message, hour in (("m-none", None), ("m-far", "12:27"), ("m-late", "15:55")):
        store.import_message(
            message, [{**event(message, "2026-09-13", 500), "time": hour}], owner="titular2",
        )
    source = sources(store)
    assert source[late] == "m-late" and "m-late" not in source  # one minute apart: the same movement
    assert source[early].startswith("titular2-import:")
    notes = {row["id"]: row["note"] for row in store.state()["transactions"]}
    assert all(notes[name].startswith("Posible duplicado de 2") for name in ("m-none", "m-far"))


def test_a_late_notice_joins_the_movement_its_statement_already_brought(tmp_path, preferences):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())

    def line(identifier: str, merchant: str, amount: int, day: str = "2026-04-13", kind: str = "purchase") -> None:
        store.record_statements([], [{
            **event(identifier, day, amount), "id": f"stmt:{identifier}", "message_id": "statement:x",
            "merchant": merchant, "kind": kind, "owner": "titular2",
        }])

    line("pizza", "PIZZERIA FICTICIA", 100)
    line("pay", "PAGO DE NOMI EMPRESA FICTICIA", 200, kind="income")
    line("other", "OTRO COMERCIO", 300)
    line("twice-a", "TIENDA DOBLE", 400)
    line("twice-b", "TIENDA DOBLE", 400, day="2026-04-14")
    line("far", "TIENDA LEJANA", 500, day="2026-04-18")
    store.decide("stmt:pizza", "family", "Compras")
    for name, merchant, amount, kind in (
        ("m-pizza", "PIZZERIA FICTICIA", 100, "purchase"), ("m-pay", "EMPRESA FICTICIA", 200, "income"),
        ("m-other", "COMERCIO DISTINTO", 300, "purchase"), ("m-twice", "TIENDA DOBLE", 400, "purchase"),
        ("m-far", "TIENDA LEJANA", 500, "purchase"),
    ):
        store.import_message(name, [{**event(name, "2026-04-13", amount), "merchant": merchant, "kind": kind,
                                     "time": "20:41"}], owner="titular2")
    source = sources(store)
    rows = {row["id"]: row for row in store.state()["transactions"]}
    assert (source["stmt:pizza"], source["stmt:pay"]) == ("m-pizza", "m-pay")
    assert "m-pizza" not in rows and "m-pay" not in rows
    assert (rows["stmt:pizza"]["decision"], rows["stmt:pizza"]["time"]) == ("family", "20:41")
    # Another merchant or too far: a movement of its own. Two lines: a person compares.
    assert rows["m-other"]["note"] is None and rows["m-far"]["note"] is None
    assert rows["m-twice"]["note"].startswith("Posible duplicado de 2 movimientos del extracto")
    # A second purchase of the same value does not join the line already taken.
    store.import_message("m-again", [{**event("m-again", "2026-04-13", 100), "merchant": "PIZZERIA FICTICIA"}], owner="titular2")
    assert "m-again" in sources(store)


def test_reprocessing_a_notice_never_deletes_the_file_movement_it_completed(tmp_path, preferences):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    twin = insert_imported(store, "titular2", "2026-11-05", 7000, kind="card_payment", category="Otros gastos")
    guessed = {**event("g", "2026-11-05", 7000), "kind": "card_payment", "category": "Otros gastos"}
    store.import_message("m-g", [guessed], owner="titular2")
    store.import_message("m-g", [], reprocess=True, owner="titular2")
    assert [row["id"] for row in store.state()["transactions"]] == [twin]


def test_sync_state_is_saved_per_mailbox_and_pruned(tmp_path):
    store = Store(tmp_path / "close.sqlite3")
    store.save_sync("titular1", "inbox", "a")
    store.save_sync("titular1", "gone", "b")
    store.save_sync("titular2", "history", "9")
    store.save_sync("titular1", "inbox", "c")
    store.prune_sync("titular1", {"inbox"})
    assert store.sync_state("titular1") == {"inbox": "c"} and store.sync_state("titular2") == {"history": "9"}


def test_scan_requires_each_mailbox_verified(tmp_path, preferences):
    store = Store(tmp_path / "close.sqlite3")
    args = (store, tmp_path)
    dates = (date(2026, 1, 1), date(2026, 2, 1))
    unverified_gmail = graph_settings(mailboxes=[{**GMAIL_BOX, "owner": "titular1", "verified": False}])
    with pytest.raises(ValueError, match=r"titular2.*verified"):
        app.scan(*args, unverified_gmail, preferences, *dates)
    unverified_graph = graph_settings(mailboxes=[OUTLOOK_BOX], folder_scan_verified=False)
    with pytest.raises(ValueError, match=r"titular1.*folder_scan_verified"):
        app.scan(*args, unverified_graph, preferences, *dates)


def test_scope_of_an_existing_outlook_configuration_is_unchanged(tmp_path, preferences, monkeypatch):
    scopes = []
    monkeypatch.setattr(app, "_walk", lambda *args: scopes.append(args[9]) or [])
    monkeypatch.setattr(app, "_report", lambda *args: None)
    [box] = load_mailboxes(graph_settings())
    app._scan_mailbox(
        None, tmp_path, graph_settings(), box, preferences, date(2026, 1, 1), date(2026, 2, 1),
        app.ScanMode(False, False, False), None, app.Progress(date(2026, 1, 1), date(2026, 2, 1)),
    )
    assert scopes == ["93411df318c2d8ea44fbb6c6de0f6697bd85c603769ef3603076c2dd4c3f2faf"]


# ---------------------------------------------------------------- end to end


class Model:
    def __init__(self) -> None:
        self.calls = 0

    def complete_json(self, system, user):
        self.calls += 1
        return {"events": [{
            "merchant": "Tienda", "account": "Desconocida", "amount_text": "$ 1.234,56",
            "currency": "COP", "date_text": "", "category": "Compras", "kind": "purchase", "savings": False,
        }]}

    def suggest_categories(self, merchants, categories, examples=None):
        return {"suggestions": []}


def two_mailboxes(tmp_path, preferences, monkeypatch, gmail_verified: bool = True):
    outlook, gmail = DeltaGraph(), FakeGmail()
    outlook.messages = [row("o1", "2026-11-13T10:00:00Z")]
    outlook.raw["o1"] = mime("o1", "Fri, 13 Nov 2026 10:00:00 +0000")
    gmail.add("before", datetime(2026, 11, 3, 15, tzinfo=timezone.utc))
    gmail.add("cutoff", datetime(2026, 11, 5, 15, tzinfo=timezone.utc))
    gmail.add("after", datetime(2026, 11, 6, 15, tzinfo=timezone.utc))
    model = Model()
    monkeypatch.setattr(app, "silent_token", lambda *args: (lambda: "t"))
    monkeypatch.setattr(app, "GraphClient", lambda token: outlook)
    monkeypatch.setattr(app.gmail_client, "silent_token", lambda path: (lambda: "t"))
    monkeypatch.setattr(app, "GmailClient", lambda token: gmail)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: model)
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    settings = graph_settings(mailboxes=[OUTLOOK_BOX, {**GMAIL_BOX, "verified": gmail_verified}])
    return store, settings, outlook, gmail, model


def test_incremental_scan_reads_both_mailboxes_from_the_same_start_and_completes_file_movements(
    tmp_path, preferences, monkeypatch, capsys,
):
    store, settings, outlook, gmail, model = two_mailboxes(tmp_path, preferences, monkeypatch)
    twin = insert_imported(store, "titular2", "2026-11-05", 123456)
    args = (store, tmp_path, settings, preferences, date(2026, 1, 1), date(2026, 11, 17))

    app.scan(*args, incremental=True)

    rows = store.state()["transactions"]
    # Both mailboxes are read from the same start; every movement now comes from a notice.
    assert sorted((row["owner"], row["day"]) for row in rows) == [
        ("titular1", "2026-11-13"), ("titular2", "2026-11-03"), ("titular2", "2026-11-05"), ("titular2", "2026-11-06"),
    ]
    assert not any(origin.startswith("titular2-import:") for origin in sources(store).values())
    completed = next(row for row in rows if row["id"] == twin)
    assert completed["decision"] == "family" and completed["note"] == "Nota del titular"
    assert gmail.raw_reads == ["before", "cutoff", "after"]
    assert store.sync_state("titular2") == {"history": "900"} and "inbox" in store.sync_state("titular1")
    output = capsys.readouterr().out
    assert "Buzon titular2 (gmail, titular Titular dos) desde 2026-01-01." in output
    assert "primera sincronizacion" in output

    calls = model.calls
    gmail.history, outlook.changes = [], []
    app.scan(*args, incremental=True)
    assert model.calls == calls and len(store.state()["transactions"]) == len(rows)
    assert "solo cambios desde la anterior" in capsys.readouterr().out


def test_an_unverified_gmail_mailbox_blocks_imports_but_allows_a_read_only_listing(
    tmp_path, preferences, monkeypatch, capsys,
):
    store, settings, outlook, gmail, model = two_mailboxes(tmp_path, preferences, monkeypatch, gmail_verified=False)
    with pytest.raises(ValueError, match="titular2"):
        app.scan(store, tmp_path, settings, preferences, date(2026, 1, 1), date(2026, 11, 17), incremental=True)
    assert model.calls == 0

    class Listing(DeltaGraph):
        def get_json(self, url, params=None):
            if "messages/delta" in url:
                raise AssertionError("read-only never uses delta")
            if url.endswith("/messages") or "/messages?" in url:
                return {"value": []}
            if "/mailFolders/" in url and "childFolders" in url:
                return {"value": []}
            if "/mailFolders/" in url:
                return {"id": "x", "displayName": "x", "childFolderCount": 0, "totalItemCount": 0}
            return super().get_json(url, params)

    monkeypatch.setattr(app, "GraphClient", lambda token: Listing())
    app.scan(store, tmp_path, settings, preferences, date(2026, 11, 1), date(2026, 12, 1), read_only=True)
    assert gmail.raw_reads == [] and store.sync_state("titular2") == {}
    assert "Gmail: 3 filas verificadas; 3 de remitentes autorizados" in capsys.readouterr().out


def test_incremental_mode_refuses_read_only_and_reprocessing(tmp_path, preferences):
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    for flags in ({"read_only": True}, {"reprocess_empty": True}):
        with pytest.raises(ValueError, match="incremental"):
            app.scan(store, tmp_path, graph_settings(), preferences, date(2026, 1, 1), date(2026, 2, 1),
                     incremental=True, **flags)


# ---------------------------------------------------------------- review queue


class InventingModel(Model):
    """Proposes a merchant missing from the notice until told to stop."""

    def __init__(self) -> None:
        super().__init__()
        self.invent = True

    def complete_json(self, system, user):
        result = super().complete_json(system, user)
        if self.invent:
            result["events"][0]["merchant"] = "Inventado"
        return result


def test_incremental_runs_retry_queued_notices_that_graph_no_longer_reports(
    tmp_path, preferences, monkeypatch, capsys,
):
    outlook = DeltaGraph()
    outlook.messages = [row("o1", "2026-11-13T10:00:00Z")]
    outlook.raw["o1"] = mime("o1", "Fri, 13 Nov 2026 10:00:03 +0000")
    model = InventingModel()
    monkeypatch.setattr(app, "silent_token", lambda *args: (lambda: "t"))
    monkeypatch.setattr(app, "GraphClient", lambda token: outlook)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: model)
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    args = (store, tmp_path, graph_settings(), preferences, date(2026, 1, 1), date(2026, 11, 17))

    app.scan(*args, incremental=True)
    assert [item["sender"] for item in store.queued_failures()] == [SENDER]
    assert store.state()["transactions"] == [] and outlook.searches == []

    # Next run: Graph reports no change, yet the queued notice is found and read again.
    model.invent = False
    outlook.searchable = {"o1"}
    app.scan(*args, incremental=True)
    assert store.queued_failures() == []
    assert [row["merchant"] for row in store.state()["transactions"]] == ["Tienda"]
    [search] = outlook.searches
    assert f"from/emailAddress/address eq '{SENDER}'" in search["$filter"]
    assert "receivedDateTime ge 2026-11-13T09:45:03Z" in search["$filter"]
    assert "Cola de revision: 1 aviso(s) leidos de nuevo" in capsys.readouterr().out

    # Once imported, nothing is searched again.
    app.scan(*args, incremental=True)
    assert len(outlook.searches) == 1


def test_gmail_finds_a_queued_notice_only_from_its_sender_near_its_time():
    box = gmail_box()
    reader = GmailSourceReader(box, [SENDER])
    moment = datetime(2026, 11, 13, 15, 2, tzinfo=timezone.utc)
    window = app.QUEUE_WINDOW
    assert [c.item_id for c in reader.locate(SENDER, moment, window)] == ["g1"]
    assert 'from:("avisos@example.test")' in box.queries[0]["q"] and "before:" in box.queries[0]["q"]
    assert reader.locate(SENDER, moment.replace(hour=17), window) == []
    with pytest.raises(ValueError):
        reader.locate("otro@example.test", moment, window)


def test_graph_search_answering_another_sender_stops():
    outlook = DeltaGraph()
    outlook.messages = [row("x", "2026-11-13T10:00:00Z", sender="otro@example.test")]
    outlook.searchable = {"x"}
    reader = GraphSourceReader(outlook, [SENDER])
    with pytest.raises(OutlookError, match="otro remitente"):
        reader.locate(SENDER, datetime(2026, 11, 13, 10, tzinfo=timezone.utc), app.QUEUE_WINDOW)


# ---------------------------------------------------------------- every unexpected Gmail answer stops


class ScriptedGmail:
    """Answers each Gmail path with what the test scripted; a callable may raise."""

    def __init__(self, **routes) -> None:
        self.routes = {"messages": {"messages": []}, "profile": {"historyId": "10"}, **routes}

    def get_json(self, url, params=None):
        path = unquote(urlparse(url).path).removeprefix("/gmail/v1/users/me/")
        answer = self.routes[path] if path in self.routes else self.routes["*"]
        if callable(answer):
            return answer(params or {})
        return answer


def gmail_meta(identifier="g1", sender=SENDER, subject="Compra Tienda", millis="1794000000000", **changes):
    headers = [{"name": "From", "value": f"Avisos <{sender}>"}, {"name": "Subject", "value": subject}]
    return {"id": identifier, "internalDate": millis, "labelIds": ["INBOX"], "payload": {"headers": headers}, **changes}


def gmail_reader(**routes) -> GmailSourceReader:
    return GmailSourceReader(ScriptedGmail(**routes), [SENDER])


def walk_gmail(reader):
    return reader.walk_folders(10, lambda candidate: None)


LISTED = {"messages": {"messages": [{"id": "g1"}]}}


@pytest.mark.parametrize("routes,error", [
    ({"messages": {"messages": "x"}}, "lista de Gmail no reconocida"),
    ({"messages": {"messages": [{"id": ""}]}}, "Falta identificador"),
    ({"messages": {"messages": [], "nextPageToken": 5}}, "Enlace de pagina"),
    ({**LISTED, "messages/g1": gmail_meta("otro")}, "otro mensaje"),
    ({**LISTED, "messages/g1": gmail_meta(millis=None)}, "Fecha de recepcion"),
    ({**LISTED, "messages/g1": gmail_meta(millis="ayer")}, "Fecha de recepcion"),
    ({**LISTED, "messages/g1": gmail_meta(payload={"headers": "x"})}, "Encabezados"),
])
def test_an_unexpected_gmail_listing_stops_the_walk(routes, error):
    with pytest.raises(OutlookError, match=error):
        walk_gmail(gmail_reader(**routes))


def test_a_gmail_notice_without_subject_is_visited_so_the_scan_can_queue_it():
    listed = []
    gmail_reader(**{**LISTED, "messages/g1": gmail_meta(subject="")}).walk_folders(
        10, lambda candidate: listed.append(candidate.subject),
    )
    assert listed == [UNREADABLE_SUBJECT]


def test_gmail_pages_are_followed_and_deleted_or_unrelated_messages_are_skipped():
    def listing(params):
        if params.get("pageToken"):
            return {"messages": [{"id": "gone"}, {"id": "other"}]}
        return {"messages": [{"id": "g1"}], "nextPageToken": "p2"}

    def missing(params):
        raise GmailError("Gmail respondio 404", status=404)
    twice = {"headers": [{"name": "From", "value": "a"}, {"name": "From", "value": "b"}]}
    reader = gmail_reader(**{
        "messages": listing, "messages/g1": gmail_meta(), "messages/gone": missing,
        "messages/other": gmail_meta("other", payload=twice),
    })
    [report] = walk_gmail(reader)
    assert (report["rows"], report["authorized"]) == (2, 1)


def test_a_gmail_metadata_failure_that_is_not_a_deletion_stops():
    def failing(params):
        raise GmailError("Gmail respondio 500", status=500)
    with pytest.raises(GmailError, match="500"):
        walk_gmail(gmail_reader(**{**LISTED, "messages/g1": failing}))


def test_mail_from_other_senders_does_not_use_up_the_limit():
    added = [{"message": {"id": name}} for name in ("g1", "x1", "x2")]
    other = {"sender": "otro@example.test"}
    reader = gmail_reader(
        history={"history": [{"messagesAdded": added}], "historyId": "20"},
        **{"messages/g1": gmail_meta("g1"), "messages/x1": gmail_meta("x1", **other), "messages/x2": gmail_meta("x2", **other)},
    )
    seen = []
    reader.walk_changes({"history": "10"}, BOGOTA, 1, lambda c: seen.append(c.item_id), lambda k, v: None)
    assert seen == ["g1"]

    outlook = DeltaGraph()
    outlook.messages = [
        row("ok", "2026-11-13T10:00:00Z"),
        *(row(f"x{n}", "2026-11-13T11:00:00Z", sender="otro@example.test") for n in range(3)),
    ]
    seen.clear()
    GraphSourceReader(outlook, [SENDER]).walk_changes({}, BOGOTA, 1, lambda c: seen.append(c.item_id), lambda k, v: None)
    assert seen == ["ok"]


def test_gmail_walk_limits_are_checked_before_reading():
    reader = gmail_reader(messages={"messages": [{"id": "a"}, {"id": "b"}]})
    for limit in (0, "5"):
        with pytest.raises(ValueError, match="positivo"):
            reader.walk_folders(limit, lambda candidate: None)
    with pytest.raises(OutlookError, match="Limite total"):
        reader.walk_folders(1, lambda candidate: None)
    for limit, since in ((0, BOGOTA), (10, datetime(2026, 11, 1))):
        with pytest.raises(ValueError):
            reader.walk_changes({}, since, limit, lambda c: None, lambda k, v: None)
    with pytest.raises(OutlookError, match="Limite total"):
        reader.walk_changes({}, BOGOTA, 1, lambda c: None, lambda k, v: None)
    with pytest.raises(ValueError, match="zona horaria"):
        reader.locate(SENDER, datetime(2026, 11, 1), timedelta(hours=1))


@pytest.mark.parametrize("history,error", [
    ({"history": "x"}, "Historial de Gmail"),
    ({"history": [{"messagesAdded": [{"message": {}}]}]}, "Falta identificador"),
    ({"history": []}, "identificador de historial"),
    ({"history": [], "historyId": "abc"}, "identificador de historial"),
    ({"history": [], "nextPageToken": 3}, "Enlace de pagina"),
])
def test_an_unexpected_gmail_history_stops(history, error):
    with pytest.raises(OutlookError, match=error):
        gmail_reader(history=history).walk_changes(
            {"history": "5"}, BOGOTA, 10, lambda c: None, lambda k, v: None,
        )


def test_gmail_history_pages_are_followed_and_a_failure_that_is_not_expiry_stops():
    def pages(params):
        if params.get("pageToken"):
            return {"history": [{"messagesAdded": [{"message": {"id": "g2"}}]}], "historyId": "12"}
        return {"history": [{"messagesAdded": [{"message": {"id": "g1"}}]}], "nextPageToken": "p2"}
    saved = []
    reader = gmail_reader(**{"history": pages, "messages/g1": gmail_meta("g1"), "messages/g2": gmail_meta("g2")})
    [report] = reader.walk_changes({"history": "5"}, BOGOTA, 10, lambda c: None, lambda k, v: saved.append(v))
    assert report["rows"] == 2 and saved == ["12"]

    def failing(params):
        raise GmailError("Gmail respondio 500", status=500)
    with pytest.raises(GmailError, match="500"):
        gmail_reader(history=failing).walk_changes({"history": "5"}, BOGOTA, 10, lambda c: None, lambda k, v: None)
    with pytest.raises(GmailError, match="identificador de historial"):
        gmail_reader(profile={"historyId": None}).walk_changes({}, BOGOTA, 10, lambda c: None, lambda k, v: None)


def test_a_queued_notice_is_located_only_for_its_exact_sender():
    other = gmail_meta("g2", sender="otro@example.test")
    reader = GmailSourceReader(ScriptedGmail(**{
        "messages": {"messages": [{"id": "g1"}, {"id": "g2"}]}, "messages/g1": gmail_meta("g1"), "messages/g2": other,
    }), [SENDER, "otro@example.test"])
    received = datetime.fromtimestamp(1794000000, timezone.utc)
    assert [c.item_id for c in reader.locate(SENDER, received, timedelta(hours=1))] == ["g1"]


@pytest.mark.parametrize("parts,error", [
    ([{"filename": "Extracto.pdf", "body": {"size": "10", "attachmentId": "a1"}}], "tamano no verificable"),
    ([{"filename": "Extracto.pdf", "body": {"size": 10, "attachmentId": "a1"}}], "no reconocido"),
    ([{"filename": "Extracto.pdf", "body": {"size": 10, "attachmentId": "a2"}}], "no valido"),
])
def test_an_unverifiable_gmail_statement_attachment_stops(parts, error):
    import re

    message = {"id": "g1", "internalDate": "1794000000000", "payload": {
        "headers": [{"name": "From", "value": SENDER}], "parts": ["x", *parts],
    }}
    reader = gmail_reader(**{
        **LISTED, "messages/g1": message,
        "messages/g1/attachments/a1": {"data": None}, "messages/g1/attachments/a2": {"data": "a"},
    })
    with pytest.raises(OutlookError, match=error):
        list(reader.statement_files(SENDER, BOGOTA, re.compile(r"Extracto\.pdf"), 100))
    for sender, since in (("a(b)@example.test", BOGOTA), (SENDER, datetime(2026, 11, 1))):
        with pytest.raises(ValueError):
            list(reader.statement_files(sender, since, re.compile("x"), 100))


def test_gmail_must_return_the_requested_source():
    reader = gmail_reader(**{"messages/g1": {"id": "otro", "raw": "x"}})
    with pytest.raises(OutlookError, match="origen del aviso"):
        reader.read(Candidate("g1", SENDER, "Compra Tienda"))


def test_a_notice_that_fails_dmarc_is_imported_marked_and_left_for_a_person(tmp_path, preferences, monkeypatch, capsys):
    outlook = DeltaGraph()
    outlook.messages = [row("bad", "2026-11-13T10:00:00Z"), row("ok", "2026-11-13T11:00:00Z")]
    outlook.raw["bad"] = mime("bad", "Fri, 13 Nov 2026 10:00:03 +0000").replace(b"dmarc=pass", b"dmarc=fail")
    outlook.raw["ok"] = mime("ok", "Fri, 13 Nov 2026 11:00:03 +0000")
    monkeypatch.setattr(app, "silent_token", lambda *args: (lambda: "t"))
    monkeypatch.setattr(app, "GraphClient", lambda token: outlook)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: Model())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    store.add_rule("Tienda", preferences.categories[0], "personal")
    app.scan(store, tmp_path, graph_settings(), preferences, date(2026, 1, 1), date(2026, 11, 17), incremental=True)
    rows = store.state()["transactions"]
    assert sorted((item["decision"] or "", item["note"]) for item in rows) == [("", UNVERIFIED_NOTE), ("personal", None)]
    assert store.state()["extraction_failures"] == []
    assert "1 aviso(s) de principal importados sin verificar su remitente" in capsys.readouterr().out


@pytest.mark.parametrize("readable", [True, False])
@pytest.mark.parametrize("forged_first", [True, False])
def test_a_forged_copy_of_a_message_id_never_hides_the_genuine_notice(
    tmp_path, preferences, monkeypatch, forged_first, readable,
):
    outlook = DeltaGraph()
    hours = {"forged": 10, "real": 11} if forged_first else {"real": 10, "forged": 11}
    outlook.messages = [row(name, f"2026-11-13T{hour}:00:00Z") for name, hour in hours.items()]
    for name, hour in hours.items():
        outlook.raw[name] = mime("real", f"Fri, 13 Nov 2026 {hour}:00:03 +0000")
    outlook.raw["forged"] = outlook.raw["forged"].replace(b"dmarc=pass", b"dmarc=fail")
    if not readable:  # its extraction fails and it waits in the queue
        extract = app.extract

        def failing(mail, *args, **kwargs):
            if not mail.verified:
                raise ValueError("ilegible")
            return extract(mail, *args, **kwargs)

        monkeypatch.setattr(app, "extract", failing)
    monkeypatch.setattr(app, "silent_token", lambda *args: (lambda: "t"))
    monkeypatch.setattr(app, "GraphClient", lambda token: outlook)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: Model())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    for _ in range(2):
        app.scan(store, tmp_path, graph_settings(), preferences, date(2026, 1, 1), date(2026, 11, 17), incremental=True)
        notes = [item["note"] for item in store.state()["transactions"]]
        # The copy is imported marked or queued when read first, and left out when the genuine one is in.
        assert notes.count(None) == 1
        assert notes.count(UNVERIFIED_NOTE) == (forged_first and readable)
        assert len(store.state()["extraction_failures"]) == (forged_first and not readable)


def test_an_unverified_notice_imported_before_under_the_plain_id_is_not_imported_again(
    tmp_path, preferences, monkeypatch,
):
    raw = mime("old", "Fri, 13 Nov 2026 10:00:03 +0000")
    outlook = DeltaGraph()
    outlook.messages = [row("old", "2026-11-13T10:00:00Z")]
    outlook.raw["old"] = raw.replace(b"dmarc=pass", b"dmarc=fail")
    monkeypatch.setattr(app, "silent_token", lambda *args: (lambda: "t"))
    monkeypatch.setattr(app, "GraphClient", lambda token: outlook)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: Model())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    candidate = Candidate("old", SENDER, outlook.messages[0]["subject"])
    plain = parse_source(raw.decode(), candidate, "outlook.live.com")
    store.import_message(plain.id, [])
    app.scan(store, tmp_path, graph_settings(), preferences, date(2026, 1, 1), date(2026, 11, 17), incremental=True)
    assert store.state()["transactions"] == []


def test_an_unverified_notice_never_keeps_an_automatic_decision():
    mail = Mail("x", SENDER, "Pago", "2026-11-13T10:00:00+00:00", "texto", verified=False)
    [event] = app.flag_unverified(mail, [{"decision": "exclude", "note": "Bre-B a la llave 1"}])
    assert event == {"decision": None, "note": f"Bre-B a la llave 1 · {UNVERIFIED_NOTE}"}


def test_a_notice_without_message_id_is_queued_and_the_sync_position_is_saved(tmp_path, preferences, monkeypatch):
    outlook = DeltaGraph()
    outlook.messages = [row("bad", "2026-11-13T10:00:00Z"), row("ok", "2026-11-13T11:00:00Z")]
    outlook.messages[0]["subject"] = ""
    outlook.raw["bad"] = mime("bad", "Fri, 13 Nov 2026 10:00:03 +0000").replace(b"Message-ID", b"X-Other")
    outlook.raw["ok"] = mime("ok", "Fri, 13 Nov 2026 11:00:03 +0000")
    monkeypatch.setattr(app, "silent_token", lambda *args: (lambda: "t"))
    monkeypatch.setattr(app, "GraphClient", lambda token: outlook)
    monkeypatch.setattr(app, "OllamaJsonModel", lambda *args: Model())
    monkeypatch.setattr(app, "require_model", lambda settings: None)
    store = Store(tmp_path / "close.sqlite3")
    store.configure(preferences.to_dict())
    app.scan(store, tmp_path, graph_settings(), preferences, date(2026, 1, 1), date(2026, 11, 17), incremental=True)
    [failure] = store.state()["extraction_failures"]
    assert (failure["field"], failure["received"]) == ("unreadable", "2026-11-13T10:00:00Z")
    assert [item["merchant"] for item in store.state()["transactions"]] == ["Tienda"]
    assert any(store.sync_state(box.name) for box in app.load_mailboxes(graph_settings()))
