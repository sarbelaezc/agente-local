"""Gmail access for the invoice organizer: the allow-listed HTTP client.

Filing a registered invoice moves its message, which needs the gmail.modify scope.
That scope would also allow trashing, sending or relabelling anything, so this client
enforces a narrower allow-list in code: GET requests under /gmail/v1/users/me/ and a
single write, POST /gmail/v1/users/me/messages/{id}/modify with exactly one existing
user label added and INBOX removed. Never delete, trash, send, mark as read or create labels.
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlparse

from mail_invoices.graph_mailbox import InvoiceGraphClient, MailboxError, has_dot_segments
from shared.storage import data_root

GMAIL_ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"
MODIFY_PATH = re.compile(r"/gmail/v1/users/me/messages/[A-Za-z0-9]+/modify")
USER_LABEL = re.compile(r"Label_\d+")
QUOTA_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}
NOT_ALLOWED = "Operación de Gmail no permitida: el agente solo lee y mueve correos."


def gmail_token_path() -> Path:
    return data_root() / "MailInvoiceAgent" / "gmail_token.json"


def _is_move(payload: object) -> bool:
    if not isinstance(payload, dict) or set(payload) != {"addLabelIds", "removeLabelIds"}:
        return False
    added, removed = payload["addLabelIds"], payload["removeLabelIds"]
    return (
        isinstance(added, list) and len(added) == 1 and isinstance(added[0], str)
        and USER_LABEL.fullmatch(added[0]) is not None and removed == ["INBOX"]
    )


def validate_gmail_request(method: str, url: str, payload: dict | None) -> None:
    """Only reads under /gmail/v1/users/me/ and the single label move may leave this process."""
    parsed = urlparse(url)
    if (
        parsed.scheme != "https" or parsed.hostname != "gmail.googleapis.com"
        or parsed.port not in (None, 443) or parsed.username or parsed.password
        or not parsed.path.startswith("/gmail/v1/users/me/") or has_dot_segments(parsed.path)
        or "%2f" in parsed.path.lower() or parsed.fragment
    ):
        raise MailboxError(NOT_ALLOWED)
    if method == "GET":
        return
    if (
        method == "POST" and MODIFY_PATH.fullmatch(unquote(parsed.path)) and not parsed.query
        and "?" not in url and _is_move(payload)
    ):
        return
    raise MailboxError(NOT_ALLOWED)


class InvoiceGmailClient(InvoiceGraphClient):
    """Gmail client with bounded retries and the read-and-move allow-list."""

    service = "Gmail"
    short_name = "Gmail"
    headers: dict[str, str] = {}

    def validate(self, method: str, url: str, payload: dict | None) -> None:
        validate_gmail_request(method, url, payload)

    def _is_quota(self, response) -> bool:
        if response.status_code != 403:
            return False
        try:
            errors = response.json()["error"]["errors"]
            return any(item.get("reason") in QUOTA_REASONS for item in errors)
        except (ValueError, KeyError, TypeError, AttributeError):
            return False
