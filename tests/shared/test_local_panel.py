"""The security both local panels share: one implementation, used unchanged by each."""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer

import httpx
import pytest

from mail_invoices.review_server import ReviewPanel
from monthly_close.server import create_server
from monthly_close.store import Store
from shared.local_panel import MAX_DISCARDED_BODY, LocalPanelHandler

CHECKS = ("valid_host", "respond", "json_response", "allowed_get", "allowed_post", "read_json", "route")


def test_both_panels_use_the_shared_checks_without_overriding_them(tmp_path):
    monthly = create_server(Store(tmp_path / "close.sqlite3"), 0)
    invoices = ReviewPanel(lambda: {"messages": []}, {}, open_browser=lambda url: None)
    try:
        for handler in (monthly.RequestHandlerClass, invoices._server.RequestHandlerClass):
            assert issubclass(handler, LocalPanelHandler)
            assert not set(CHECKS) & set(vars(handler)), handler
            assert handler.csrf  # each panel run has its own token
    finally:
        monthly.server_close()
        invoices._server.server_close()


@pytest.fixture
def echo():
    """A minimal panel that answers its route and body, to test the shared checks alone."""
    class Handler(LocalPanelHandler):
        csrf = "token-de-prueba"
        max_body = 100

        def do_POST(self) -> None:
            if not self.allowed_post():
                return
            try:
                self.json_response(200, {"route": self.route, "body": self.read_json()})
            except ValueError as error:
                self.json_response(400, {"error": str(error)})

    def start(csrf: str = "token-de-prueba", max_body: int = 100):
        handler = type("Panel", (Handler,), {"csrf": csrf, "max_body": max_body})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        started.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}"

    started: list = []
    yield start
    for server, thread in started:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def post(url: str, body: str, token: str = "token-de-prueba", path: str = "/api/eco?x=1") -> httpx.Response:
    headers = {"Origin": url, "X-CSRF-Token": token, "Content-Type": "application/json"}
    return httpx.post(url + path, content=body, headers=headers, trust_env=False)


def test_routes_ignore_the_query_and_bodies_respect_the_panel_limit(echo):
    url = echo()
    answer = post(url, json.dumps({"a": 1}))
    assert answer.status_code == 200 and answer.json() == {"route": "/api/eco", "body": {"a": 1}}
    too_big = post(url, json.dumps({"a": "x" * 200}))
    assert too_big.status_code == 400 and too_big.json()["error"] == "Tamaño de solicitud inválido."
    assert post(url, "[1]").json()["error"] == "Solicitud JSON inválida."


def test_a_deeply_nested_body_is_refused_with_an_answer(echo):
    url = echo(max_body=200_000)
    answer = post(url, "[" * 100_000 + "]" * 100_000)
    assert answer.status_code == 400 and answer.json()["error"] == "Solicitud JSON demasiado anidada."


def test_a_panel_without_its_token_refuses_every_post(echo):
    url = echo(csrf="")
    refused = post(url, "{}", token="")
    assert refused.status_code == 403 and refused.json() == {"error": "Solicitud local no autorizada."}


def test_only_a_well_formed_post_with_an_old_token_is_told_to_reload(echo):
    url = echo()
    stale = post(url, "{}", token="token-de-otra-ejecucion")
    assert stale.status_code == 403 and stale.json()["code"] == "csrf"
    # A request from another origin learns nothing beyond the refusal.
    foreign = httpx.post(url + "/api/eco", content="{}", trust_env=False, headers={
        "Origin": "http://evil.example", "X-CSRF-Token": "x", "Content-Type": "application/json",
    })
    assert foreign.status_code == 403 and foreign.json() == {"error": "Solicitud local no autorizada."}


def _handler(server, headers):
    handler = LocalPanelHandler.__new__(LocalPanelHandler)
    handler.server, handler.headers = server, headers
    return handler


@pytest.mark.parametrize("length, read", [(200, 200), (MAX_DISCARDED_BODY + 1, 0)])
def test_an_oversized_body_is_dropped_within_a_bound_and_ends_the_connection(length, read):
    import io

    handler = _handler(object(), {"Content-Length": str(length)})
    handler.max_body, handler.rfile = 100, io.BytesIO(b"x" * length)
    with pytest.raises(ValueError, match="Tamaño de solicitud inválido."):
        handler.read_json()
    assert handler.close_connection is True and handler.rfile.tell() == read


def test_a_refused_body_is_read_before_answering():
    # Unread data makes Windows reset the connection: the client would not see the refusal.
    import io

    handler, answers = _handler(object(), {"Content-Length": "50"}), []
    handler.max_body, handler.rfile = 100, io.BytesIO(b"x" * 50)
    handler.json_response = lambda status, value: answers.append((status, handler.rfile.tell()))
    handler.refuse(403, {})
    assert answers == [(403, 50)] and handler.close_connection is True


def test_a_handler_outside_an_http_server_accepts_no_host_or_origin():
    handler = _handler(object(), {"Host": "127.0.0.1:1", "Origin": "http://127.0.0.1:1"})
    assert handler.valid_host() is False and handler.valid_origin() is False


def test_a_malformed_cookie_is_no_session(monkeypatch):
    import http.cookies
    from types import SimpleNamespace

    def broken(self, rawdata):
        raise http.cookies.CookieError("malformed")
    monkeypatch.setattr(http.cookies.SimpleCookie, "load", broken)
    lan = SimpleNamespace(cookie="__Host-sesion-cierre", devices=SimpleNamespace(device_for=lambda token: "x"))
    assert _handler(SimpleNamespace(lan_access=lan), {"Cookie": "sesion=x"}).paired_device() is None


def test_a_refused_post_with_an_unreadable_length_is_still_answered(echo):
    import socket
    from urllib.parse import urlsplit

    url = echo()
    port = urlsplit(url).port
    lines = [
        "POST /api/eco HTTP/1.1", f"Host: 127.0.0.1:{port}", "Origin: http://evil.example",
        "Content-Type: application/json", "Content-Length: x", "", "",
    ]
    request = "\r\n".join(lines).encode()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
        connection.sendall(request)
        answer = connection.recv(1024)
    assert answer.startswith(b"HTTP/1.0 403")
