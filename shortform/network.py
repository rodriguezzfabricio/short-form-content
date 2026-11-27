"""Bounded HTTP requests and per-service retry pacing."""
import json
import os
import random
import re
import time
from email.message import Message
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import certifi
from curl_cffi import requests
from curl_cffi.curl import CURL_WRITEFUNC_ERROR

from .core import IMPERSONATIONS

REDIRECTS = {301, 302, 303, 307, 308}
SENSITIVE_HEADERS = {"authorization", "x-goog-api-key", "cookie", "proxy-authorization"}


class FetchError(RuntimeError):
    def __init__(self, message, *, code=None, unavailable=False):
        super().__init__(message)
        self.code = code
        self.unavailable = unavailable


def diagnostic(message):
    text = re.sub(r"https?://[^\s\[\]<>]+", "[URL]", str(message))
    return " ".join(text.split())[:400]


class Network:
    def __init__(self, settings):
        self.settings = settings
        self.next_start = {}
        self.profiles = settings.get("net", {}).get("impersonate", IMPERSONATIONS)
        self.random = random.Random(settings.get("net", {}).get("seed"))

    def request(self, url, headers, data, timeout, max_bytes):
        profile = self.random.choice(self.profiles)
        deadline = time.monotonic() + timeout
        for hop in range(11):
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
                raise FetchError("Expected an HTTP(S) URL without URL credentials")
            body = bytearray()

            def receive(chunk):
                body.extend(chunk[:max_bytes + 1 - len(body)])
                return CURL_WRITEFUNC_ERROR if len(body) > max_bytes else len(chunk)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise requests.exceptions.Timeout("Redirect deadline exceeded")
            try:
                response = requests.request(
                    "GET" if data is None else "POST", url, headers=headers, data=data,
                    content_callback=receive, impersonate=profile, allow_redirects=False,
                    timeout=remaining, verify=certifi.where(),
                )
            except requests.exceptions.RequestException as exc:
                if len(body) <= max_bytes or exc.response is None:
                    raise
                response = exc.response
            code = response.status_code
            location = response.headers.get("Location")
            if code in REDIRECTS and location and (data is None or code in {301, 302, 303}):
                if hop == 10:
                    raise FetchError("Too many HTTP redirects", code=code)
                url = urljoin(url, location)
                headers = {key: value for key, value in headers.items()
                           if key.casefold() not in SENSITIVE_HEADERS | {"content-type", "content-length", "host"}}
                data = None
                continue
            if 200 <= code < 300 and len(body) > max_bytes:
                raise FetchError("Response exceeded the byte limit")
            return bytes(body), response

    def pace(self, service):
        now = time.monotonic()
        delay = max(0, self.next_start.get(service, now) - now)
        max_wait = max(self.settings["retry"]["max_seconds"], self.settings["rate_seconds"].get(service, 2))
        if delay > max_wait:
            raise FetchError(f"{service} requested a longer retry window; try again in {int(delay) + 1} seconds", code=429)
        time.sleep(delay)
        self.next_start[service] = time.monotonic() + self.settings["rate_seconds"].get(service, 2)

    def backoff(self, service, attempt, retry_after=None):
        rules = self.settings["retry"]
        delay = min(rules["max_seconds"], rules["base_seconds"] * 2**attempt)
        if retry_after:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                try:
                    delay = max(delay, parsedate_to_datetime(retry_after).timestamp() - time.time())
                except (TypeError, ValueError, OverflowError):
                    pass
        self.next_start[service] = max(self.next_start.get(service, 0), time.monotonic() + delay)
        return delay <= rules["max_seconds"]

    def get(self, url, service, *, headers=None, payload=None, timeout=None, max_bytes=8_000_000):
        headers = dict(headers or {})
        if urlsplit(url).hostname == "oauth.reddit.com":
            headers.setdefault("User-Agent", self.settings["auth"]["reddit_user_agent"])
        if payload is not None:
            headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode() if payload is not None else None
        attempts = self.settings["retry"]["attempts"] if payload is None else 1
        for attempt in range(attempts):
            self.pace(service)
            try:
                body, response = self.request(url, headers, data, timeout or self.settings["http_timeout"], max_bytes)
            except (requests.exceptions.RequestException, OSError) as exc:
                if attempt + 1 < attempts and self.backoff(service, attempt):
                    continue
                raise FetchError(f"Network error: {diagnostic(exc)}") from None
            code = response.status_code
            if 200 <= code < 300:
                content = Message()
                if content_type := response.headers.get("Content-Type"):
                    content["Content-Type"] = content_type
                return body, response.url, content.get_content_type()
            if code in {408, 429, 500, 502, 503, 504}:
                retry_allowed = self.backoff(service, attempt, response.headers.get("Retry-After"))
                if attempt + 1 < attempts and retry_allowed:
                    continue
            raise FetchError(f"HTTP {code}", code=code, unavailable=code in {401, 403, 404, 410, 451})

    def json(self, url, service, **options):
        body, final, _ = self.get(url, service, **options)
        try:
            return json.loads(body), final
        except (ValueError, UnicodeError):
            raise FetchError("Expected a JSON response") from None


def apify_token():
    return os.environ.get("APIFY_TOKEN", "").strip()
