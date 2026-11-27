"""Bounded HTTP requests and per-service retry pacing."""
import json
import os
import re
import ssl
import time
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import certifi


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
        self.ssl = ssl.create_default_context(cafile=certifi.where())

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
        headers = {"User-Agent": self.settings["auth"]["reddit_user_agent"], **(headers or {})}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        sensitive = {key: headers.pop(key) for key in tuple(headers)
                     if key.casefold() in {"authorization", "x-goog-api-key"}}
        request = Request(url, data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
        for key, value in sensitive.items():
            request.add_unredirected_header(key, value)
        attempts = self.settings["retry"]["attempts"] if payload is None else 1
        for attempt in range(attempts):
            self.pace(service)
            try:
                with urlopen(request, timeout=timeout or self.settings["http_timeout"], context=self.ssl) as response:
                    body = response.read(max_bytes + 1)
                    if len(body) > max_bytes:
                        raise FetchError("Response exceeded the byte limit")
                    return body, response.geturl(), response.headers.get_content_type()
            except HTTPError as exc:
                retryable = exc.code in {408, 429, 500, 502, 503, 504}
                retry_after = exc.headers.get("Retry-After")
                exc.close()
                if retryable:
                    retry_allowed = self.backoff(service, attempt, retry_after)
                    if attempt + 1 < attempts and retry_allowed:
                        continue
                raise FetchError(f"HTTP {exc.code}", code=exc.code, unavailable=exc.code in {401, 403, 404, 410, 451}) from None
            except (URLError, TimeoutError, OSError) as exc:
                if attempt + 1 < attempts and self.backoff(service, attempt):
                    continue
                raise FetchError(f"Network error: {diagnostic(exc.reason if isinstance(exc, URLError) else exc)}") from None

    def json(self, url, service, **options):
        body, final, _ = self.get(url, service, **options)
        try:
            return json.loads(body), final
        except (ValueError, UnicodeError):
            raise FetchError("Expected a JSON response") from None


def apify_token():
    return os.environ.get("APIFY_TOKEN", "").strip()
