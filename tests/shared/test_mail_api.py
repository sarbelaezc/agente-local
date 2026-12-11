"""The mailbox API checks both features share: URLs, waits, Gmail parts and base64url."""
from __future__ import annotations

import base64
import time
from html.parser import HTMLParser

import httpx
import pytest

from shared.mail_api import (
    GMAIL_QUOTA_WAITS, GMAIL_ROOT, closed_markup, gmail_decode, gmail_parts, gmail_quota_exceeded, gmail_quota_wait,
    is_gmail_url,
)


@pytest.mark.parametrize("url,allowed", [
    (f"{GMAIL_ROOT}/messages", True),
    (f"{GMAIL_ROOT}/messages#x", False),
    (f"{GMAIL_ROOT}/messages/a%2Fb", False),
    (f"{GMAIL_ROOT}/messages/%2e%2e/x", False),
    ("http://gmail.googleapis.com/gmail/v1/users/me/messages", False),
    ("https://gmail.googleapis.com:8443/gmail/v1/users/me/messages", False),
    ("https://u:p@gmail.googleapis.com/gmail/v1/users/me/messages", False),
    ("https://gmail.googleapis.com/gmail/v1/users/otro/messages", False),
])
def test_only_the_users_own_gmail_api_receives_the_token(url, allowed):
    assert is_gmail_url(url) is allowed


@pytest.mark.parametrize("response,quota", [
    (httpx.Response(429), True),
    (httpx.Response(403, json={"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}), True),
    (httpx.Response(403, json={"error": {"message": "Quota exceeded for quota metric"}}), True),
    (httpx.Response(403, json={"error": {"errors": [{"reason": "insufficientPermissions"}]}}), False),
    (httpx.Response(403, json={"error": "texto"}), False),
    (httpx.Response(403, text="no json"), False),
    (httpx.Response(500), False),
])
def test_only_the_per_minute_quota_is_a_wait(response, quota):
    assert gmail_quota_exceeded(response) is quota


def test_quota_waits_follow_the_schedule_or_a_longer_retry_after():
    plain = httpx.Response(429)
    assert [gmail_quota_wait(plain, attempt) for attempt in range(6)] == [15.0, 30.0, 60.0, 60.0, 60.0, 60.0]
    assert gmail_quota_wait(httpx.Response(429, headers={"Retry-After": "40"}), 0) == 40.0
    assert gmail_quota_wait(httpx.Response(429, headers={"Retry-After": "1"}), 1) == GMAIL_QUOTA_WAITS[1]


def test_parts_are_walked_depth_first_and_base64url_without_padding_is_read():
    payload = {"id": 1, "parts": [{"id": 2, "parts": [{"id": 3}]}, "no es parte", {"id": 4}]}
    assert [part["id"] for part in gmail_parts(payload)] == [1, 2, 3, 4]
    encoded = base64.urlsafe_b64encode("Peña?>".encode()).decode().rstrip("=")
    assert gmail_decode(encoded) == "Peña?>".encode()
    with pytest.raises(ValueError):
        gmail_decode("a")


def test_parts_nested_without_end_are_read_without_recursion():
    payload = {"id": 0}
    for number in range(1, 5000):
        payload = {"id": number, "parts": [payload]}
    assert len(list(gmail_parts(payload))) == 5000


@pytest.mark.parametrize("html", [
    "<p>a &lt; b</p><!-- <b>x</b> --><i>c</i>", "<!--[if mso]><td><![endif]--><p>Hola</p>",
    "<a href='x?a=1&b=2'>l</a> 2 < 3", "<style>p > a {}</style><br/>",
])
def test_well_formed_markup_is_left_as_it_is(html):
    assert closed_markup(html) == html.replace("2 < 3", "2 &lt; 3")


@pytest.mark.parametrize("piece", ["<!--", "<a ", "<a b='", "</a", "<a b=c ", "<!", "<?", "<!-- >", "<a <b>"])
def test_unclosed_markup_is_read_at_once(piece):
    started = time.perf_counter()
    parser = HTMLParser()
    parser.feed(closed_markup(piece * (200_000 // len(piece))))
    parser.close()
    assert time.perf_counter() - started < 5
