"""Google sign-in and token refresh shared by every feature that reads a Gmail mailbox.

Each caller names the single scope it needs; a session granted anything else is refused.
Nothing here talks to Gmail itself: only Google's sign-in and token-refresh endpoints.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from shared.run_log import terminal_only

READONLY = "https://www.googleapis.com/auth/gmail.readonly"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"


class GoogleAuthError(RuntimeError):
    """Google sign-in or session failure."""


class GoogleSessionError(GoogleAuthError):
    """The saved Google session is missing, expired or revoked: only a new sign-in fixes it."""


def _google():
    try:
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow, WSGITimeoutError
    except ImportError as exc:
        raise GoogleAuthError("Falta el paquete google-auth-oauthlib. Ejecuta: pip install -e \".[dev]\"") from exc
    return Credentials, Request, (RefreshError, TransportError), (InstalledAppFlow, WSGITimeoutError)


def access_token(credentials) -> str:
    token = credentials.token
    if not isinstance(token, str) or not token:
        raise GoogleSessionError("Google no devolvió un token de acceso válido. Ejecuta login con ese buzón.")
    return token


def save(credentials, cache_path: Path) -> None:
    """Write the session atomically; a session without an access token is never saved."""
    access_token(credentials)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = cache_path.with_suffix(".tmp")
    temporary.write_text(credentials.to_json(), encoding="utf-8")
    os.replace(temporary, cache_path)


def _only_scope(credentials, scope: str) -> None:
    granted = set(getattr(credentials, "granted_scopes", None) or credentials.scopes or [])
    if granted != {scope}:
        raise GoogleAuthError(
            f"Google concedió permisos distintos de {scope.rsplit('/', 1)[-1]}; no se guarda la sesión."
        )


def silent_token(cache_path: Path, scope: str) -> Callable[[], str]:
    """Return tokens from the saved session only; never opens a browser unattended."""
    credentials_type, request_type, (refresh_error, transport_error), _flow = _google()
    if not cache_path.is_file():
        raise GoogleSessionError("Sesión de Google ausente. Ejecuta el comando login con ese buzón.")
    try:
        credentials = credentials_type.from_authorized_user_file(str(cache_path), [scope])
    except ValueError as exc:
        raise GoogleSessionError("Sesión de Google ilegible. Ejecuta el comando login con ese buzón.") from exc

    def token() -> str:
        if not credentials.valid:
            if not credentials.refresh_token:
                raise GoogleSessionError("Sesión de Google vencida. Ejecuta el comando login con ese buzón.")
            try:
                credentials.refresh(request_type())
            except refresh_error as exc:
                raise GoogleSessionError(
                    "Google no renovó la sesión (vencida o revocada). Ejecuta el comando login con ese buzón."
                ) from exc
            except transport_error as exc:
                raise GoogleAuthError("No se pudo contactar con Google para renovar la sesión.") from exc
            save(credentials, cache_path)
        return access_token(credentials)

    return token


def sign_in(client_secrets: Path, scope: str, timeout_seconds: int | None = None):
    """Sign in through the person's browser and return credentials limited to `scope`.

    The agent never handles the password. Nothing is saved here: the caller saves
    the session once it has checked the account. With timeout_seconds the wait for
    the sign-in ends instead of blocking an unattended run.
    """
    _credentials, _request, _errors, (flow_type, timeout_error) = _google()
    if not client_secrets.is_file():
        raise GoogleAuthError(
            f"Falta {client_secrets.name} en la carpeta de datos local (cliente OAuth de escritorio)."
        )
    flow = flow_type.from_client_secrets_file(str(client_secrets), [scope])
    try:
        with terminal_only():  # the sign-in link stays out of the run log
            credentials = flow.run_local_server(
                host="localhost", port=0, open_browser=True, timeout_seconds=timeout_seconds,
                authorization_prompt_message="Abre este enlace si el navegador no se abrió: {url}",
                success_message="Sesión de Google guardada. Puedes cerrar esta pestaña.",
            )
    except timeout_error as exc:
        raise GoogleSessionError("Nadie inició sesión en Google a tiempo; la sesión sigue vencida.") from exc
    _only_scope(credentials, scope)
    return credentials
