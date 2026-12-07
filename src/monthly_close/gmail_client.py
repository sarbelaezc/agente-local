from __future__ import annotations

from pathlib import Path
from typing import Callable

from monthly_close.graph_client import GraphClient, GraphError
from shared import gmail_auth
from shared.mail_api import GMAIL_QUOTA_WAITS, GMAIL_ROOT, gmail_quota_exceeded, gmail_quota_wait, is_gmail_url

# Read-only: this scope cannot send, label, archive or delete messages.
SCOPES = [gmail_auth.READONLY]


class GmailError(GraphError):
    """Gmail failure; the CLI stops the same way as for Microsoft Graph."""


class GmailSessionError(GmailError):
    """The saved Google session is missing, expired or revoked: only a new sign-in fixes it."""


def validate_gmail_url(url: str) -> str:
    """Never send the bearer token anywhere except the Gmail API over HTTPS."""
    if not is_gmail_url(url):
        raise GmailError("Solo se permite la API de Gmail por HTTPS; no se envía el token a otros destinos.")
    return url


class GmailClient(GraphClient):
    """Read-only Gmail API client: GET only, bounded retries, Gmail host allow-list."""

    service = "Gmail"
    error = GmailError
    retries = len(GMAIL_QUOTA_WAITS)

    @staticmethod
    def validate(url: str) -> str:
        return validate_gmail_url(url)

    def _wait(self, response, attempt: int) -> float | None:
        if gmail_quota_exceeded(response):
            return gmail_quota_wait(response, attempt)
        return super()._wait(response, attempt)


def _translated(call, *args, **kwargs):
    """Run a shared Google call and raise this feature's own errors."""
    try:
        return call(*args, **kwargs)
    except gmail_auth.GoogleSessionError as exc:
        raise GmailSessionError(str(exc)) from exc
    except gmail_auth.GoogleAuthError as exc:
        raise GmailError(str(exc)) from exc


def silent_token(cache_path: Path) -> Callable[[], str]:
    """Return tokens from the saved session only; never opens a browser unattended."""
    token = _translated(gmail_auth.silent_token, cache_path, gmail_auth.READONLY)
    return lambda: _translated(token)


def interactive_login(
    client_secrets: Path, cache_path: Path, timeout_seconds: int | None = None,
    expected: str | None = None,
) -> str:
    """Sign in through the person's browser; the agent never handles the password.

    client_secrets is the OAuth desktop client downloaded from Google Cloud; it lives
    in the local data folder, outside Git. With timeout_seconds the wait for the
    sign-in ends instead of blocking an unattended run. With expected, a session of
    another Google account is refused and never saved.
    """
    credentials = _translated(gmail_auth.sign_in, client_secrets, gmail_auth.READONLY, timeout_seconds)
    client = GmailClient(lambda: _translated(gmail_auth.access_token, credentials))
    try:
        address = client.get_json(f"{GMAIL_ROOT}/profile").get("emailAddress")
    finally:
        client.close()
    if not isinstance(address, str):
        raise GmailError("Google no devolvio la cuenta de la sesion; no se guarda.")
    if expected is not None and address.lower() != expected.lower():
        raise GmailSessionError("Se inicio sesion con otra cuenta de Google; no se guarda la sesion.")
    _translated(gmail_auth.save, credentials, cache_path)
    return address
