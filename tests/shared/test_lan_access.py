"""Opening a panel to the home network: certificate, pairing, sessions and the shared checks."""
from __future__ import annotations

import ipaddress
import socket
import sqlite3
import threading
import time
from collections import Counter

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.x509.verification import PolicyBuilder, Store as TrustStore, VerificationError

from mail_invoices.review_server import ReviewPanel
from monthly_close.store import Store
from shared import lan_access
from shared.lan_access import (
    CODE_SECONDS, MAX_CODES, MAX_CONNECTIONS, MAX_FAILURES, MAX_RECENT_CODES, MAX_TOTAL_CONNECTIONS, SESSION_SECONDS, DeviceRegistry, LanAccess, LanError,
    Pairing, ensure_authority, issue_server_certificate, require_private,
)
from shared.local_panel import LocalPanelHandler, remote_device

# A second loopback address stands in for the computer's address on the home network.
NETWORK_ADDRESS = "127.0.0.2"
TOKEN = "token-de-prueba"


# ------------------------------------------------------------------ certificate


def _verify(authority: x509.Certificate, leaf: x509.Certificate, address: str) -> None:
    verifier = PolicyBuilder().store(TrustStore([authority])).build_server_verifier(
        x509.IPAddress(ipaddress.ip_address(address)),
    )
    verifier.verify(leaf, [])


def test_the_home_authority_vouches_only_for_private_addresses(tmp_path):
    authority = ensure_authority(tmp_path)
    assert ensure_authority(tmp_path).fingerprint(hashes.SHA256()) == authority.fingerprint(hashes.SHA256())
    for address in ("192.168.1.20", "10.0.0.5", "172.16.3.4"):
        cert_path, _ = issue_server_certificate(tmp_path, address)
        _verify(authority, x509.load_pem_x509_certificate(cert_path.read_bytes()), address)
    # Even signed by the same key, a public address is outside the authority's constraints.
    cert_path, _ = issue_server_certificate(tmp_path, "8.8.8.8")
    with pytest.raises(VerificationError, match="constraint"):
        _verify(authority, x509.load_pem_x509_certificate(cert_path.read_bytes()), "8.8.8.8")


@pytest.mark.parametrize("kind", ["private", "public"])
def test_an_unsupported_issuer_key_stops_before_writing_a_certificate(tmp_path, monkeypatch, kind):
    authority = ensure_authority(tmp_path)
    key = x25519.X25519PrivateKey.generate()
    if kind == "private":
        (tmp_path / "ca.key").write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
    else:
        class UnsupportedAuthority:
            subject = authority.subject

            def public_key(self):
                return key.public_key()

        monkeypatch.setattr(lan_access, "ensure_authority", lambda folder: UnsupportedAuthority())
    with pytest.raises(LanError, match="autoridad"):
        issue_server_certificate(tmp_path, "192.168.1.20")
    assert not (tmp_path / "servidor.crt").exists()
    assert not (tmp_path / "servidor.key").exists()


@pytest.mark.parametrize("address", ["8.8.8.8", "100.64.0.1", "169.254.1.1", "127.0.0.1"])
def test_only_a_private_network_address_is_accepted(address):
    assert require_private("192.168.0.10") == "192.168.0.10"
    with pytest.raises(LanError):
        require_private(address)


# ------------------------------------------------------------------ pairing and devices


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def test_a_code_works_once_only_for_the_client_that_asked_and_before_it_expires():
    shown, clock = [], Clock()
    pairing = Pairing(shown.append, clock)
    pairing.request("Celular", "192.168.1.30", "cierre")
    code = shown[-1].split("Código: ")[1][:9]
    pairing.request("Intruso", "192.168.1.66", "cierre")  # with a code of its own
    if shown[-1].split("Código: ")[1][:9] != code:
        with pytest.raises(LanError):
            pairing.confirm(code, "192.168.1.66")
    assert pairing.confirm(code, "192.168.1.30") == "Celular"
    with pytest.raises(LanError):
        pairing.confirm(code, "192.168.1.30")  # used
    pairing.request("Tableta", "192.168.1.31", "cierre")
    clock.now += 301
    with pytest.raises(LanError):
        pairing.confirm(shown[-1].split("Código: ")[1][:9], "192.168.1.31")


def test_failed_codes_close_pairing_until_the_panel_restarts():
    shown = []
    pairing = Pairing(shown.append)
    pairing.request("Celular", "192.168.1.30", "cierre")
    code = shown[-1].split("Código: ")[1][:9]
    for _ in range(MAX_FAILURES):
        with pytest.raises(LanError):
            pairing.confirm("00000000" if code.replace(" ", "") != "00000000" else "11111111", "192.168.1.30")
    with pytest.raises(LanError, match="bloqueado"):
        pairing.confirm(code, "192.168.1.30")
    with pytest.raises(LanError, match="bloqueado"):
        pairing.request("Celular", "192.168.1.30", "cierre")


def test_a_device_that_spends_its_codes_or_attempts_does_not_stop_another():
    shown = []
    pairing = Pairing(shown.append)
    for _ in range(MAX_CODES):
        pairing.request("Intruso", "192.168.1.66", "cierre")
    code = shown[-1].split("Código: ")[1][:9]
    for _ in range(MAX_FAILURES):
        with pytest.raises(LanError):
            pairing.confirm(_wrong(code), "192.168.1.66")
    pairing.request("Celular", "192.168.1.30", "cierre")
    assert pairing.confirm(shown[-1].split("Código: ")[1][:9], "192.168.1.30") == "Celular"


def test_all_devices_ask_for_a_limited_number_of_codes_for_a_few_minutes_only():
    now = [1000.0]
    shown = []
    pairing = Pairing(shown.append, clock=lambda: now[0])
    for number in range(MAX_RECENT_CODES):  # a stranger that changes its address
        pairing.request("Intruso", f"192.168.1.{number + 1}", "cierre")
    with pytest.raises(LanError, match="espera unos minutos"):
        pairing.request("Celular", "192.168.1.200", "cierre")
    now[0] += CODE_SECONDS
    pairing.request("Celular", "192.168.1.200", "cierre")
    assert pairing.confirm(shown[-1].split("Código: ")[1][:9], "192.168.1.200") == "Celular"


def test_all_devices_together_hold_a_limited_number_of_connections():
    from shared.lan_access import _TlsServer

    server = object.__new__(_TlsServer)
    server._open, server._open_lock = Counter(), threading.Lock()
    for number in range(MAX_TOTAL_CONNECTIONS):
        assert server.verify_request(None, (f"192.168.1.{number % 250 + 1}", 0))
        server._open[f"192.168.1.{number % 250 + 1}"] += 1
    assert not server.verify_request(None, ("192.168.1.251", 0))


def _wrong(code: str) -> str:
    return "00000000" if code.replace(" ", "") != "00000000" else "11111111"


def test_codes_from_devices_without_a_pending_code_do_not_close_pairing():
    shown = []
    pairing = Pairing(shown.append)
    # With nothing pending, any device of the network could otherwise use up the attempts.
    for number in range(MAX_FAILURES):
        with pytest.raises(LanError, match="pide uno nuevo"):
            pairing.confirm("12345678", f"192.168.1.{60 + number}")
    pairing.request("Celular", "192.168.1.30", "cierre")
    code = shown[-1].split("Código: ")[1][:9]
    for number in range(MAX_FAILURES):
        with pytest.raises(LanError, match="pide uno nuevo"):
            pairing.confirm(code, f"192.168.1.{60 + number}")
    assert pairing.confirm(code, "192.168.1.30") == "Celular"


def test_an_expired_code_asks_for_a_new_one_without_using_an_attempt():
    shown, clock = [], Clock()
    pairing = Pairing(shown.append, clock)
    pairing.request("Celular", "192.168.1.30", "cierre")
    clock.now += 301
    for _ in range(MAX_FAILURES):
        with pytest.raises(LanError, match="pide uno nuevo"):
            pairing.confirm(shown[-1].split("Código: ")[1][:9], "192.168.1.30")
    pairing.request("Celular", "192.168.1.30", "cierre")
    assert pairing.confirm(shown[-1].split("Código: ")[1][:9], "192.168.1.30") == "Celular"


def test_a_successful_pairing_starts_the_attempts_again():
    shown = []
    pairing = Pairing(shown.append)
    for name in ("Celular", "Tableta"):
        pairing.request(name, "192.168.1.30", "cierre")
        code = shown[-1].split("Código: ")[1][:9]
        for _ in range(MAX_FAILURES - 1):
            with pytest.raises(LanError, match="Código incorrecto"):
                pairing.confirm(_wrong(code), "192.168.1.30")
        assert pairing.confirm(code, "192.168.1.30") == name


def test_the_terminal_reports_each_failed_code_with_the_attempts_left():
    shown = []
    pairing = Pairing(shown.append)
    pairing.request("Celular", "192.168.1.30", "cierre")
    code = shown[-1].split("Código: ")[1][:9]
    with pytest.raises(LanError, match=f"Te quedan {MAX_FAILURES - 1} intentos"):
        pairing.confirm(_wrong(code), "192.168.1.30")
    assert shown[-1] == (
        f"Código fallido para «Celular» (192.168.1.30): quedan {MAX_FAILURES - 1} intentos."
    )
    for _ in range(MAX_FAILURES - 3):
        with pytest.raises(LanError):
            pairing.confirm(_wrong(code), "192.168.1.30")
    with pytest.raises(LanError, match="Te queda 1 intento\\.$"):
        pairing.confirm(_wrong(code), "192.168.1.30")
    assert shown[-1] == "Código fallido para «Celular» (192.168.1.30): queda 1 intento."


def test_sessions_keep_only_a_hash_expire_and_can_be_revoked(tmp_path):
    clock = Clock()
    registry = DeviceRegistry(tmp_path / "dispositivos.json", clock)
    token = registry.pair("Celular")
    other = registry.pair("Tableta")
    assert token not in (tmp_path / "dispositivos.json").read_text(encoding="utf-8")
    assert registry.device_for(token) == "Celular" and registry.device_for("") is None
    assert registry.revoke("Celular") == 1 and registry.device_for(token) is None
    clock.now += SESSION_SECONDS + 1
    assert registry.device_for(other) is None


def test_a_name_in_use_is_refused_until_its_session_ends(tmp_path):
    clock = Clock()
    registry = DeviceRegistry(tmp_path / "dispositivos.json", clock)
    first = registry.pair("Celular")
    # A second device with the same name would log the first one out and share its audit name.
    with pytest.raises(LanError, match="devices -Revoke"):
        registry.pair("celular")
    assert registry.device_for(first) == "Celular"
    clock.now += SESSION_SECONDS + 1
    second = registry.pair("Celular")
    assert registry.device_for(second) == "Celular" and len(registry.devices()) == 1


def test_a_taken_name_is_refused_before_a_code_is_shown(network_panel):
    url, shown = network_panel
    with _client(url) as client:
        assert _pair(client, shown).status_code == 200
    codes = len(shown)
    with _client(url) as other:
        answer = other.post("/api/pairing/request", json={"name": "Celular"})
        assert answer.status_code == 400 and "Ya hay un dispositivo" in answer.json()["error"]
    assert len(shown) == codes


# ------------------------------------------------------------------ server


@pytest.fixture
def network_panel(tmp_path):
    """An echo panel served on 127.0.0.1 and, like -Red, on the network address."""
    class Handler(LocalPanelHandler):
        csrf = TOKEN

        def do_GET(self) -> None:
            if self.allowed_get():
                self.json_response(200, {"device": remote_device.get()})

        def do_POST(self) -> None:
            if self.allowed_post():
                self.json_response(200, {"device": remote_device.get(), "body": self.read_json()})

    shown: list[str] = []
    lan = LanAccess("cierre", announce=shown.append, folder=tmp_path, address=NETWORK_ADDRESS, port=0)
    server = lan.serve(Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    yield f"https://{NETWORK_ADDRESS}:{server.server_port}", shown
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


def _client(url: str) -> httpx.Client:
    # The authority only vouches for private addresses, so the test address is not verified here;
    # test_the_home_authority_vouches_only_for_private_addresses covers the certificate.
    return httpx.Client(base_url=url, verify=False, trust_env=False, headers={"Origin": url})


def _pair(client: httpx.Client, shown: list[str], name: str = "Celular") -> httpx.Response:
    assert client.post("/api/pairing/request", json={"name": name}).status_code == 200
    return client.post("/api/pairing/confirm", json={"code": shown[-1].split("Código: ")[1][:9]})


def test_a_device_cannot_hold_every_thread_of_the_panel(network_panel):
    url, _ = network_panel
    address = (NETWORK_ADDRESS, int(url.rsplit(":", 1)[1]))
    idle = [socket.create_connection(address, timeout=5) for _ in range(MAX_CONNECTIONS)]
    try:
        with socket.create_connection(address, timeout=5) as extra:
            try:
                assert extra.recv(1) == b""  # closed at once, without a handshake
            except ConnectionError:
                pass
    finally:
        for connection in idle:
            connection.close()
    for _ in range(50):  # the closed ones give their place back
        try:
            with _client(url) as client:
                assert client.get("/emparejar").status_code == 200
            break
        except httpx.TransportError:
            time.sleep(0.1)
    else:
        pytest.fail("The panel did not accept connections again")


def test_an_unpaired_device_only_reaches_the_pairing_page(network_panel):
    url, _ = network_panel
    with _client(url) as client:
        home = client.get("/", follow_redirects=False)
        assert home.status_code == 303 and home.headers["location"] == "/emparejar"
        page = client.get("/emparejar").text
        assert page.startswith("<!doctype html>")
        # A fingerprint served by the server being checked proves nothing: the page sends the
        # person to the one the device shows when installing the certificate.
        assert "al instalarlo" in page and 'id="fingerprint"' not in page
        assert client.get("/api/pairing/info").json() == {"panel": "cierre"}
        assert b"BEGIN CERTIFICATE" in client.get("/certificado-red-de-casa.crt").content
        assert client.get("/api/state").status_code == 401
        # The CSRF token alone is not enough without a paired session; the page is told to pair.
        refused = client.post("/api/decision", json={}, headers={"X-CSRF-Token": TOKEN})
        assert refused.status_code == 403 and refused.json()["code"] == "pairing"


def test_a_paired_device_gets_a_strict_session_and_its_name_is_audited(network_panel):
    url, shown = network_panel
    with _client(url) as client:
        paired = _pair(client, shown)
        assert paired.status_code == 200
        cookie = paired.headers["set-cookie"]
        for attribute in ("__Host-sesion-cierre=", "HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
            assert attribute in cookie
        assert client.get("/api/state").json() == {"device": "Celular"}
        assert shown[-1].startswith("«Celular» quedó emparejado con el panel de cierre")
        answer = client.post("/api/decision", json={"a": 1}, headers={"X-CSRF-Token": TOKEN})
        assert answer.json() == {"device": "Celular", "body": {"a": 1}}
        # The session does not replace the other checks.
        stale = client.post("/api/decision", json={})
        assert stale.status_code == 403 and stale.json()["code"] == "csrf"
        foreign = client.post("/api/decision", json={}, headers={"X-CSRF-Token": TOKEN, "Origin": url.replace("https", "http")})
        assert foreign.status_code == 403 and "code" not in foreign.json()
        assert client.get("/api/state", headers={"Host": f"192.168.1.20:{url.rsplit(':', 1)[1]}"}).status_code == 403


def test_a_wrong_code_gives_no_session(network_panel):
    url, shown = network_panel
    with _client(url) as client:
        client.post("/api/pairing/request", json={"name": "Celular"})
        code = shown[-1].split("Código: ")[1][:9].replace(" ", "")
        wrong = "0" * 8 if code != "0" * 8 else "1" * 8
        answer = client.post("/api/pairing/confirm", json={"code": wrong})
        assert answer.status_code == 400 and "set-cookie" not in answer.headers
        assert client.get("/api/state").status_code == 401


def test_pairing_calls_still_need_the_exact_origin(network_panel):
    url, _ = network_panel
    with _client(url) as client:
        answer = client.post("/api/pairing/request", json={"name": "Celular"}, headers={"Origin": "https://ejemplo.com"})
        assert answer.status_code == 403


def test_the_invoice_panel_serves_the_network_only_while_it_runs(tmp_path):
    lan = LanAccess("facturas", announce=lambda text: None, folder=tmp_path, address=NETWORK_ADDRESS, port=0)
    panel = ReviewPanel(lambda: {"messages": []}, {}, open_browser=lambda url: None, lan=lan)
    panel.start()
    url = f"https://{NETWORK_ADDRESS}:{panel._network.server_port}"
    with _client(url) as client:
        assert client.get("/api/view").status_code == 401
    panel.stop()
    assert panel._network.socket.fileno() == -1


def test_the_monthly_audit_records_the_device_behind_a_change(tmp_path):
    store = Store(tmp_path / "close.sqlite3")
    token = remote_device.set("Celular")
    try:
        with store.connect() as db:
            Store._audit(db, "decision", "movimiento-1", "family")
    finally:
        remote_device.reset(token)
    with store.connect() as db:
        Store._audit(db, "decision", "movimiento-2", "personal")
    with sqlite3.connect(store.path) as db:
        rows = db.execute("SELECT target, device FROM audit ORDER BY id").fetchall()
    assert rows == [("movimiento-1", "Celular"), ("movimiento-2", None)]


# ------------------------------------------------------------------ remaining refusals and the command


class Probe:
    """A UDP socket stand-in: no packet leaves this computer."""

    def __init__(self, address: str | None) -> None:
        self.address = address

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def connect(self, target):
        if self.address is None:
            raise OSError("Sin red")

    def getsockname(self):
        return (self.address, 50000)


@pytest.mark.parametrize("address,result", [
    ("192.168.1.20", "192.168.1.20"), ("8.8.8.8", "no es de una red privada"), (None, "No se encontró"),
])
def test_the_home_address_is_found_only_on_a_private_network(monkeypatch, address, result):
    monkeypatch.setattr(lan_access.socket, "socket", lambda *args: Probe(address))
    if address == result:
        assert lan_access.private_address() == result
    else:
        with pytest.raises(LanError, match=result):
            lan_access.private_address()


@pytest.mark.parametrize("name", [None, "", " ", "x" * 41, "Celular\u0007", "-All", 'a"; b', "$(x)", "a`b", "a\\", "a\u201db"])
def test_a_device_name_must_be_short_printable_text(name):
    with pytest.raises(LanError):
        lan_access.clean_device_name(name)


def test_a_damaged_device_list_stops_instead_of_admitting_anyone(tmp_path):
    path = tmp_path / "dispositivos.json"
    path.write_text("{roto", encoding="utf-8")
    with pytest.raises(LanError, match="No se pudo leer"):
        DeviceRegistry(path).device_for("token")


def test_a_damaged_device_list_is_refused_with_an_answer(network_panel, tmp_path):
    url, shown = network_panel
    with _client(url) as client:
        assert _pair(client, shown).status_code == 200
        (tmp_path / "dispositivos-cierre.json").write_text("{roto", encoding="utf-8")
        for answer in (
            client.get("/api/state"), client.get("/", follow_redirects=False),
            client.post("/api/decision", json={}, headers={"X-CSRF-Token": TOKEN}),
        ):
            # Any device, paired or not, gets a plain reason; the detail stays in the terminal.
            assert answer.status_code == 503
            assert answer.json() == {"error": "El panel no puede comprobar los dispositivos emparejados; revisa la terminal del computador."}
        assert "No se pudo leer dispositivos-cierre.json" in shown[-1]


@pytest.mark.parametrize("content", [
    "[]", '{"devices": {}}', '{"devices": [1]}', '{"devices": [{"name": "Celular"}]}',
    '{"devices": [{"name": "Celular", "token_sha256": "x", "paired_at": "hoy", "expires_at": 1}]}',
])
def test_a_device_list_with_another_shape_stops_instead_of_admitting_anyone(tmp_path, content):
    path = tmp_path / "dispositivos.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(lan_access.UnreadableDevices, match="no es una lista de dispositivos"):
        DeviceRegistry(path).device_for("token")


@pytest.mark.parametrize("step", ["request", "confirm"])
def test_pairing_with_a_damaged_device_list_hides_the_detail(network_panel, tmp_path, step):
    url, shown = network_panel
    with _client(url) as client:
        if step == "confirm":
            assert client.post("/api/pairing/request", json={"name": "Celular"}).status_code == 200
        (tmp_path / "dispositivos-cierre.json").write_text("{roto", encoding="utf-8")
        if step == "request":
            answer = client.post("/api/pairing/request", json={"name": "Celular"})
        else:
            answer = client.post("/api/pairing/confirm", json={"code": shown[-1].split("Código: ")[1][:9]})
    assert answer.status_code == 503
    assert answer.json() == {"error": "El panel no puede comprobar los dispositivos emparejados; revisa la terminal del computador."}
    assert "No se pudo leer dispositivos-cierre.json" in shown[-1]


def test_pairing_and_revoking_leave_only_the_list_and_its_lock(tmp_path):
    path = tmp_path / "dispositivos.json"
    DeviceRegistry(path).pair("Tablet")
    DeviceRegistry(path).pair("Celular")
    assert DeviceRegistry(path).revoke("Tablet") == 1
    assert [device.name for device in DeviceRegistry(path).devices()] == ["Celular"]
    assert sorted(item.name for item in tmp_path.iterdir()) == ["dispositivos.json", "dispositivos.json.lock"]


def test_a_failed_replace_keeps_the_list_and_leaves_no_temporary_file(tmp_path, monkeypatch):
    path = tmp_path / "dispositivos.json"
    DeviceRegistry(path).pair("Tablet")
    before = path.read_bytes()

    def refuse(source, target):
        raise PermissionError("en uso")

    monkeypatch.setattr(lan_access.os, "replace", refuse)
    with pytest.raises(PermissionError):
        DeviceRegistry(path).pair("Celular")
    monkeypatch.undo()
    assert path.read_bytes() == before
    assert sorted(item.name for item in tmp_path.iterdir()) == ["dispositivos.json", "dispositivos.json.lock"]


def test_the_device_list_lock_is_exclusive_across_handles(tmp_path):
    path = tmp_path / "dispositivos.json"
    entered = threading.Event()
    release = threading.Event()
    order = []

    def hold():
        with lan_access._locked(path):
            order.append("first")
            entered.set()
            release.wait(5)
        order.append("first released")

    thread = threading.Thread(target=hold)
    thread.start()
    assert entered.wait(5)
    def wait_for_lock():
        with lan_access._locked(path):
            order.append("second")

    waiting = threading.Thread(target=wait_for_lock)
    waiting.start()
    waiting.join(0.3)
    assert order == ["first"]
    release.set()
    thread.join(5)
    waiting.join(15)
    assert order == ["first", "first released", "second"]


def test_a_run_shows_a_limited_number_of_codes():
    shown = []
    pairing = Pairing(shown.append)
    for _ in range(MAX_CODES):
        pairing.request("Celular", "192.168.1.30", "cierre")
    with pytest.raises(LanError, match="demasiados códigos"):
        pairing.request("Celular", "192.168.1.30", "cierre")
    assert len(shown) == MAX_CODES


def test_a_device_is_revoked_whatever_the_case_of_its_name(tmp_path):
    registry = DeviceRegistry(tmp_path / "dispositivos.json")
    token = registry.pair("Teléfono")
    assert registry.revoke("teléfono") == 1 and registry.device_for(token) is None


def test_revoking_an_unknown_device_leaves_the_list_untouched(tmp_path):
    registry = DeviceRegistry(tmp_path / "dispositivos.json")
    registry.pair("Celular")
    before = (tmp_path / "dispositivos.json").read_bytes()
    assert registry.revoke("Tableta") == 0
    assert (tmp_path / "dispositivos.json").read_bytes() == before


def test_an_unknown_panel_cannot_be_opened_to_the_network(tmp_path):
    with pytest.raises(LanError, match="Panel desconocido"):
        LanAccess("otro", folder=tmp_path, address=NETWORK_ADDRESS)


def test_the_https_server_refuses_what_is_not_a_tcp_connection(tmp_path, monkeypatch):
    lan = LanAccess("cierre", announce=lambda text: None, folder=tmp_path, address=NETWORK_ADDRESS, port=0)
    server = lan.serve(LocalPanelHandler)
    try:
        with pytest.raises(LanError, match="conexión TCP"):
            server.finish_request(object(), ("127.0.0.1", 1))
        monkeypatch.setattr(lan_access.socketserver.TCPServer, "server_bind", lambda self: setattr(self, "server_address", "x"))
        with pytest.raises(LanError, match="no es válida"):
            server.server_bind()
    finally:
        server.server_close()


def test_the_devices_command_lists_and_revokes_paired_devices(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(lan_access, "lan_folder", lambda: tmp_path)
    DeviceRegistry(tmp_path / "dispositivos-cierre.json").pair("Celular")
    assert lan_access.main([]) == 0
    listed = capsys.readouterr().out
    assert "Panel de cierre: 1 dispositivo(s) con sesión vigente." in listed and "- Celular (vence " in listed
    assert "Panel de facturas: ningún dispositivo(s)" in listed
    assert lan_access.main(["--revoke", "Celular"]) == 0
    assert "Panel de cierre: 1 dispositivo(s) revocado(s)." in capsys.readouterr().out
    DeviceRegistry(tmp_path / "dispositivos-facturas.json").pair("Tableta")
    assert lan_access.main(["--revoke-all"]) == 0
    assert DeviceRegistry(tmp_path / "dispositivos-facturas.json").active() == []
    (tmp_path / "dispositivos-cierre.json").write_text("{roto", encoding="utf-8")
    assert lan_access.main([]) == 1
    assert capsys.readouterr().err.startswith("Detenido: No se pudo leer")


def test_the_network_folder_is_inside_the_local_data(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTE_LOCAL_DATA", str(tmp_path))
    assert lan_access.lan_folder() == tmp_path / "red-local"
