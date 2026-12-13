"""Opt-in access to a local panel from other devices on the home network.

Off unless a command asks for it (`-Red`). The panel then also listens, over HTTPS,
on this computer's private address. A device must be paired before it sees
anything: it asks for a one-time code, the code appears only in this computer's
terminal, and typing it gives the device a session cookie that expires. Paired
devices are kept per panel, by a hash of their session token, and can be listed
and revoked with `python -m shared.lan_access`.

The certificate comes from a local authority created once on this computer. It
is limited by name constraints to private IPv4 addresses, so installing it on a
phone cannot vouch for any public site.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import secrets
import socket
import socketserver
import ssl
import sys
import tempfile
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.types import (
    CertificateIssuerPrivateKeyTypes, CertificateIssuerPublicKeyTypes,
)
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from shared.storage import data_root

PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
# Fixed so a single firewall rule (`lan-firewall` in the launcher) can allow them.
PANEL_PORTS = {"cierre": 8767, "facturas": 8768}
SESSION_SECONDS = 12 * 3600
CODE_SECONDS = 5 * 60
# Failed codes allowed to one device per run; then it cannot pair until the panel restarts.
MAX_FAILURES = 5
# Codes one device may ask for; each one is announced in the terminal, so asking is limited too.
MAX_CODES = 10
# Codes all devices together may ask for within CODE_SECONDS: a device that changes its
# address to get more guesses waits, and a stranger who asks for many blocks pairing for
# minutes, never until the panel restarts.
MAX_RECENT_CODES = 20
# Connections one device may hold open; a browser uses about six.
MAX_CONNECTIONS = 16
# Connections all devices together may hold open; each one takes a thread.
MAX_TOTAL_CONNECTIONS = 64
SOCKET_TIMEOUT = 30
CA_NAME = "agente-local red de casa"


# How often the network server checks whether to stop; a stop waits up to this long.
SERVE_POLL_SECONDS = 0.5


class LanError(ValueError):
    """The panel cannot be opened to the network, or a pairing step was refused."""


class UnreadableDevices(LanError):
    """The list of paired devices cannot be read; nobody is admitted until it is fixed."""


def lan_folder() -> Path:
    return data_root() / "red-local"


def private_address() -> str:
    """This computer's address on the home network; refuses anything but a private IPv4.

    Connecting a UDP socket only chooses the outgoing interface: no packet is sent.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed to a real host
            address = probe.getsockname()[0]
        except OSError as error:
            raise LanError(f"No se encontró la dirección de la red local: {error}") from error
    return require_private(address)


def require_private(address: str) -> str:
    """The address itself when it belongs to a private home network (RFC 1918)."""
    if not any(ipaddress.ip_address(address) in net for net in PRIVATE_NETWORKS):
        raise LanError(f"La dirección {address} no es de una red privada; no se abre el panel a la red.")
    return address


# ------------------------------------------------------------------ certificates


def _replace_file(path: Path, data: bytes) -> None:
    """Write through a temporary file of its own, so two processes never share one."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name, suffix=".tmp", delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, path)
    except OSError:
        os.unlink(tmp.name)
        raise


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on path + ".lock" across processes; the system frees it on exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)  # retries for about ten seconds
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:  # pragma: no cover - the project runs on Windows; kept so the module stays portable
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )


def ensure_authority(folder: Path) -> x509.Certificate:
    """The local certificate authority, created on first use; its certificate is ca.crt."""
    cert_path, key_path = folder / "ca.crt", folder / "ca.key"
    if cert_path.is_file() and key_path.is_file():
        return x509.load_pem_x509_certificate(cert_path.read_bytes())
    folder.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CA_NAME)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=5 * 365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        # Only private IPv4 addresses; the reserved .invalid name rules out every DNS name.
        .add_extension(
            x509.NameConstraints(
                permitted_subtrees=[x509.DNSName("agente-local.invalid")]
                + [x509.IPAddress(net) for net in PRIVATE_NETWORKS],
                excluded_subtrees=None,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    _replace_file(key_path, _key_pem(key))
    _replace_file(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return cert


def issue_server_certificate(folder: Path, address: str) -> tuple[Path, Path]:
    """A fresh 30-day certificate for this address, signed by the local authority."""
    authority = ensure_authority(folder)
    ca_key = serialization.load_pem_private_key((folder / "ca.key").read_bytes(), password=None)
    public_key = authority.public_key()
    if not isinstance(ca_key, CertificateIssuerPrivateKeyTypes) or not isinstance(public_key, CertificateIssuerPublicKeyTypes):
        raise LanError("La clave de la autoridad local no permite emitir certificados.")
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "agente-local")]))
        .issuer_name(authority.subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(public_key), critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_path, key_path = folder / "servidor.crt", folder / "servidor.key"
    _replace_file(key_path, _key_pem(key))
    _replace_file(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def fingerprint(cert: x509.Certificate) -> str:
    """SHA-256 fingerprint, as phones show it, to check the authority installed is this one."""
    return ":".join(f"{byte:02X}" for byte in cert.fingerprint(hashes.SHA256()))


# ------------------------------------------------------------------ devices


def _now() -> float:
    return time.time()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


UNSAFE_IN_COMMAND = frozenset('"$`\\\u201c\u201d\u201e')


def clean_device_name(value: object) -> str:
    if not isinstance(value, str):
        raise LanError("Nombre de dispositivo inválido.")
    name = " ".join(value.split())
    if not 1 <= len(name) <= 40 or not name.isprintable():
        raise LanError("Escribe un nombre de dispositivo de 1 a 40 caracteres.")
    # The terminal shows the name inside a PowerShell command to copy (devices -Revoke).
    if name.startswith("-") or set(name) & UNSAFE_IN_COMMAND:
        raise LanError("El nombre del dispositivo no puede empezar por guion ni llevar comillas dobles, $, ` o \\.")
    return name


@dataclass(frozen=True)
class Device:
    name: str
    token_sha256: str
    paired_at: float
    expires_at: float


def _is_device(item: object) -> bool:
    return (
        isinstance(item, dict) and set(item) == {"name", "token_sha256", "paired_at", "expires_at"}
        and isinstance(item["name"], str) and isinstance(item["token_sha256"], str)
        and all(type(item[key]) in (int, float) for key in ("paired_at", "expires_at"))
    )


class DeviceRegistry:
    """Paired devices of one panel, in a JSON file; only token hashes are stored.

    The file is read on every check, so a revocation from another terminal applies
    at once.
    """

    def __init__(self, path: Path, clock: Callable[[], float] = _now) -> None:
        self.path, self._clock = path, clock
        self._lock = threading.Lock()

    def devices(self) -> list[Device]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as error:
            raise UnreadableDevices(f"No se pudo leer {self.path.name}: {error}") from error
        items = raw.get("devices") if isinstance(raw, dict) else None
        if not isinstance(items, list) or not all(_is_device(item) for item in items):
            raise UnreadableDevices(f"No se pudo leer {self.path.name}: su contenido no es una lista de dispositivos.")
        return [Device(**item) for item in items]

    def _save(self, devices: list[Device]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps({"devices": [vars(d) for d in devices]}, ensure_ascii=False, indent=2)
        _replace_file(self.path, data.encode("utf-8"))

    def active(self) -> list[Device]:
        now = self._clock()
        return [device for device in self.devices() if device.expires_at > now]

    def device_for(self, token: str) -> str | None:
        """The name of the device holding this session token, while it has not expired."""
        if not token:
            return None
        digest = _token_hash(token)
        for device in self.active():
            if secrets.compare_digest(device.token_sha256, digest):
                return device.name
        return None

    def check_name_free(self, name: str) -> None:
        """Refuse a name an unexpired device already uses: it would take over that session,
        and the audit could not tell the two devices apart."""
        if any(device.name.casefold() == name.casefold() for device in self.active()):
            raise LanError(
                f"Ya hay un dispositivo emparejado con el nombre «{name}»: usa otro nombre, "
                f"o revócalo en la terminal con devices -Revoke \"{name}\"."
            )

    def pair(self, name: str) -> str:
        """Register a device under a free name and return its session token; expired ones are dropped."""
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock, _locked(self.path):
            self.check_name_free(name)
            self._save(self.active() + [Device(name, _token_hash(token), now, now + SESSION_SECONDS)])
        return token

    def revoke(self, name: str | None) -> int:
        """Remove one device by name, or every device when name is None; returns how many."""
        with self._lock, _locked(self.path):
            devices = self.devices()
            # Names are unique regardless of case (check_name_free), so revoke them the same way.
            kept = [
                device for device in devices
                if name is not None and device.name.casefold() != name.casefold()
            ]
            if len(kept) != len(devices):
                self._save(kept)
            return len(devices) - len(kept)


class Pairing:
    """One-time codes, shown only in this computer's terminal, that pair a device.

    Codes, attempts and the pending code are kept per network address, so a device that
    spends its own never keeps another one from pairing.
    """

    def __init__(self, announce: Callable[[str], None], clock: Callable[[], float] = _now) -> None:
        self._announce, self._clock = announce, clock
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, str, float]] = {}  # client -> name, code, expires
        self._failures: Counter[str] = Counter()
        self._codes: Counter[str] = Counter()
        self._recent: deque[float] = deque()  # when each code of the last CODE_SECONDS was shown

    def request(self, name: str, client: str, panel: str) -> None:
        with self._lock:
            self._check_open(client)
            if self._codes[client] >= MAX_CODES:
                raise LanError("Este dispositivo ya pidió demasiados códigos; reinicia el panel en el computador.")
            now = self._clock()
            while self._recent and self._recent[0] <= now - CODE_SECONDS:
                self._recent.popleft()
            if len(self._recent) >= MAX_RECENT_CODES:
                raise LanError("Se pidieron demasiados códigos en los últimos minutos; espera unos minutos.")
            self._recent.append(now)
            self._codes[client] += 1
            code = f"{secrets.randbelow(10**8):08d}"
            self._pending[client] = (name, code, now + CODE_SECONDS)
        self._announce(
            f"El dispositivo «{name}» ({client}) pide entrar al panel de {panel}. "
            f"Código: {code[:4]} {code[4:]} (vence en {CODE_SECONDS // 60} minutos). "
            "Si no lo pediste tú, no lo escribas en ningún lado."
        )

    def confirm(self, code: object, client: str) -> str:
        """The paired device's name for a correct code from the client that asked for it.

        Only a wrong guess at a code pending for this client uses an attempt. A success
        starts its attempts again.
        """
        with self._lock:
            self._check_open(client)
            pending = self._pending.get(client)
            if pending is None or pending[2] <= self._clock():
                raise LanError("No hay un código vigente para este dispositivo: pide uno nuevo.")
            typed = "".join(code.split()) if isinstance(code, str) else ""
            if not secrets.compare_digest(typed.encode(), pending[1].encode()):
                self._failures[client] += 1
                left = MAX_FAILURES - self._failures[client]
                if left <= 0:
                    del self._pending[client]
                    self._announce(
                        f"Emparejamiento bloqueado para {client} por códigos fallidos; "
                        "reinicia el panel para volver a intentarlo."
                    )
                    self._check_open(client)
                attempts = "queda 1 intento" if left == 1 else f"quedan {left} intentos"
                self._announce(f"Código fallido para «{pending[0]}» ({client}): {attempts}.")
                raise LanError(f"Código incorrecto. Te {attempts}.")
            del self._pending[client], self._failures[client]
            return pending[0]

    def _check_open(self, client: str) -> None:
        if self._failures[client] >= MAX_FAILURES:
            raise LanError("Emparejamiento bloqueado por códigos fallidos; reinicia el panel en el computador.")


# ------------------------------------------------------------------ server


class _TlsServer(ThreadingHTTPServer):
    """HTTPS server whose TLS handshake runs in each request's thread, with a timeout."""

    daemon_threads = True
    server_name: str

    def __init__(self, address: tuple[str, int], handler, context: ssl.SSLContext, lan: LanAccess) -> None:
        self.context, self.lan_access = context, lan
        self._open: Counter[str] = Counter()
        self._open_lock = threading.Lock()
        super().__init__(address, handler)

    def server_bind(self) -> None:
        # HTTPServer would look up the address's DNS name, which stalls for seconds on Windows.
        socketserver.TCPServer.server_bind(self)
        address = self.server_address
        if not isinstance(address, tuple) or not isinstance(address[0], str):
            raise LanError("La dirección del servidor HTTPS no es válida.")
        self.server_name = address[0]
        self.server_port = address[1]

    def verify_request(self, request, client_address) -> bool:
        """Refuse a connection while its device, or all of them, hold too many; each takes a thread."""
        with self._open_lock:
            return (
                self._open[client_address[0]] < MAX_CONNECTIONS
                and self._open.total() < MAX_TOTAL_CONNECTIONS
            )

    def process_request(self, request, client_address) -> None:
        with self._open_lock:
            self._open[client_address[0]] += 1
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._open_lock:
                self._open[client_address[0]] -= 1

    def finish_request(self, request, client_address) -> None:
        if not isinstance(request, socket.socket):
            raise LanError("La solicitud HTTPS no contiene una conexión TCP.")
        request.settimeout(SOCKET_TIMEOUT)
        try:
            tls = self.context.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return  # a device that does not trust the certificate yet, or a port scan
        try:
            super().finish_request(tls, client_address)
        finally:
            tls.close()


class LanAccess:
    """Everything one panel needs to accept paired devices from the home network."""

    def __init__(
        self, panel: str, *, announce: Callable[[str], None] = print, folder: Path | None = None,
        address: str | None = None, port: int | None = None, clock: Callable[[], float] = _now,
    ) -> None:
        if panel not in PANEL_PORTS:
            raise LanError(f"Panel desconocido: {panel}.")
        self.panel = panel
        self.folder = folder or lan_folder()
        self.address = address or private_address()
        self.port = PANEL_PORTS[panel] if port is None else port
        self.cookie = f"__Host-sesion-{panel}"
        self.devices = DeviceRegistry(self.folder / f"dispositivos-{panel}.json", clock)
        self.pairing = Pairing(announce, clock)
        self.announce = announce
        self.authority = ensure_authority(self.folder)

    def serve(self, handler) -> ThreadingHTTPServer:
        """Bind the HTTPS server for this panel's handler; the caller runs serve_forever."""
        cert, key = issue_server_certificate(self.folder, self.address)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server = _TlsServer((self.address, self.port), handler, context, self)
        self.port = server.server_port
        self.announce(
            f"Panel en la red local: https://{self.address}:{self.port}/ (solo dispositivos emparejados). "
            f"Huella del certificado de la red de casa: {fingerprint(self.authority)}"
        )
        return server

    def announce_paired(self, name: str) -> None:
        """Tell this computer's terminal that a device now holds a session."""
        self.announce(
            f"«{name}» quedó emparejado con el panel de {self.panel} "
            f"(sesión de {SESSION_SECONDS // 3600} horas; revócalo con devices -Revoke \"{name}\")."
        )

    @property
    def authority_pem(self) -> bytes:
        return self.authority.public_bytes(serialization.Encoding.PEM)

    def session_cookie(self, token: str) -> str:
        return f"{self.cookie}={token}; Path=/; Max-Age={SESSION_SECONDS}; HttpOnly; Secure; SameSite=Strict"


def start_in_background(server: ThreadingHTTPServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": SERVE_POLL_SECONDS}, daemon=True)
    thread.start()
    return thread


# ------------------------------------------------------------------ command line


def main(argv: list[str] | None = None) -> int:
    """List or revoke the devices paired with each panel."""
    parser = argparse.ArgumentParser(description="Dispositivos emparejados con los paneles en la red local.")
    parser.add_argument("--revoke", metavar="NOMBRE", help="Revoca este dispositivo en los dos paneles.")
    parser.add_argument("--revoke-all", action="store_true", help="Revoca todos los dispositivos.")
    args = parser.parse_args(argv)
    try:
        for panel in PANEL_PORTS:
            registry = DeviceRegistry(lan_folder() / f"dispositivos-{panel}.json")
            if args.revoke_all or args.revoke:
                removed = registry.revoke(None if args.revoke_all else args.revoke)
                print(f"Panel de {panel}: {removed} dispositivo(s) revocado(s).")
                continue
            active = registry.active()
            print(f"Panel de {panel}: {len(active) or 'ningún'} dispositivo(s) con sesión vigente.")
            for device in active:
                until = datetime.fromtimestamp(device.expires_at).strftime("%Y-%m-%d %H:%M")
                print(f"  - {device.name} (vence {until})")
    except LanError as error:
        print(f"Detenido: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
