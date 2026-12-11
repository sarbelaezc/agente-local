"""Pieces of the mailbox HTTP APIs (Microsoft Graph and Gmail) that both features use.

Each feature keeps its own client, its own allow-list of operations and its own errors;
this module only answers questions about URLs and responses, so the same check is
never written twice.
"""
from __future__ import annotations

import base64
import binascii
import re
import re
from collections.abc import Iterator
from urllib.parse import unquote, urlparse

GMAIL_HOST = "gmail.googleapis.com"
GMAIL_ROOT = f"https://{GMAIL_HOST}/gmail/v1/users/me"
# Gmail answers 403 (or 429) when the per-user query quota of the minute is spent.
GMAIL_QUOTA_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
# Waits long enough for that minute to pass.
GMAIL_QUOTA_WAITS = (15.0, 30.0, 60.0, 60.0)


def has_dot_segments(path: str) -> bool:
    """httpx resolves "." and ".." before sending, which would escape the checked prefix."""
    return any(part in {".", ".."} for part in unquote(path).split("/"))


def is_api_url(url: str, host: str, prefix: str) -> bool:
    """Whether url is HTTPS to host under prefix, with nothing that could send the token elsewhere."""
    parsed = urlparse(url)
    return (
        parsed.scheme == "https" and parsed.hostname == host and parsed.port in (None, 443)
        and not parsed.username and not parsed.password and not parsed.fragment
        and parsed.path.startswith(prefix) and not has_dot_segments(parsed.path)
        and "%2f" not in parsed.path.lower()
    )


def is_gmail_url(url: str) -> bool:
    return is_api_url(url, GMAIL_HOST, "/gmail/v1/users/me/")


def retry_after(response) -> float:
    """The Retry-After the API asked for, between 0 and 60 seconds; 5 when absent or unreadable."""
    try:
        return max(0.0, min(float(response.headers.get("Retry-After", "5")), 60.0))
    except (TypeError, ValueError):
        return 5.0


def error_fields(response) -> tuple[str, str]:
    """API error code and message; these describe the API call, never message content."""
    try:
        error = response.json().get("error", {})
        return str(error.get("code", "")), str(error.get("message", ""))
    except (ValueError, AttributeError):
        return "", ""


def gmail_quota_exceeded(response) -> bool:
    """Gmail's per-minute query quota, never a permission refusal (those stop the run)."""
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    try:
        error = response.json().get("error", {})
        reasons = {item.get("reason") for item in error.get("errors", []) if isinstance(item, dict)}
        message = str(error.get("message", ""))
    except (ValueError, AttributeError, TypeError):
        return False
    return bool(reasons & GMAIL_QUOTA_REASONS) or message.startswith("Quota exceeded")


def gmail_quota_wait(response, attempt: int) -> float:
    """Seconds to wait after a quota answer: the schedule, or longer if Gmail asks for it."""
    wait = GMAIL_QUOTA_WAITS[min(attempt, len(GMAIL_QUOTA_WAITS) - 1)]
    return max(wait, retry_after(response)) if "Retry-After" in response.headers else wait


def gmail_parts(payload: dict) -> Iterator[dict]:
    """The message payload and every nested part, depth first; parts that are not objects are skipped."""
    pending = [payload]
    while pending:  # not recursive: the sender decides how deep a message nests
        part = pending.pop()
        yield part
        pending.extend(child for child in reversed(part.get("parts") or []) if isinstance(child, dict))


# The start of a tag that meets another tag, or the end, before its own ">".
_UNCLOSED_TAG = re.compile(r"<(?=[/a-z][^<>]*(?:<|\Z))", re.IGNORECASE)


def closed_markup(html: str) -> str:
    """The HTML with every unclosed tag or comment turned into plain text.

    Python's HTMLParser goes through the rest of the text again for each one, so a mail
    made of them would take minutes to read.
    """
    end = html.rfind("-->") + 1
    html = html[:end] + html[end:].replace("<!--", "&lt;!--")
    end = html.rfind(">") + 1
    return _UNCLOSED_TAG.sub("&lt;", html[:end] + html[end:].replace("<", "&lt;"))


# The start of a tag that meets another tag, or the end, before its own ">".
_UNCLOSED_TAG = re.compile(r"<(?=[/a-z][^<>]*(?:<|\Z))", re.IGNORECASE)


def closed_markup(html: str) -> str:
    """The HTML with every unclosed tag or comment turned into plain text.

    Python's HTMLParser goes through the rest of the text again for each one, so a mail
    made of them would take minutes to read.
    """
    end = html.rfind("-->") + 1
    html = html[:end] + html[end:].replace("<!--", "&lt;!--")
    end = html.rfind(">") + 1
    return _UNCLOSED_TAG.sub("&lt;", html[:end] + html[end:].replace("<", "&lt;"))


def gmail_decode(data: str) -> bytes:
    """Gmail's base64url without padding; ValueError when it is not."""
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except binascii.Error as exc:
        raise ValueError("base64url no válido") from exc
