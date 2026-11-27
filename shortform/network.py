"""Bounded HTTP requests and per-service retry pacing."""
import json
import math
import os
import random
import re
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from email.message import Message
from email.utils import parsedate_to_datetime
from enum import StrEnum
from threading import BoundedSemaphore, Lock
from urllib.parse import urlencode, urljoin, urlsplit

import certifi
from curl_cffi import requests
from curl_cffi.curl import CURL_WRITEFUNC_ERROR

from .core import IMPERSONATIONS
from .manifest import RunManifest

REDIRECTS = {301, 302, 303, 307, 308}
SENSITIVE_HEADERS = {"authorization", "x-goog-api-key", "cookie", "proxy-authorization"}


class BlockClass(StrEnum):
    RATE_LIMITED = "rate_limited"
    TLS_BLOCK = "tls_block"
    JS_CHALLENGE = "js_challenge"
    LOGIN_WALL = "login_wall"
    GEO_BLOCK = "geo_block"
    DEAD_CONTENT = "dead_content"
    EXTRACTOR_ROT = "extractor_rot"
    TRANSIENT = "transient"


UNAVAILABLE = {BlockClass.LOGIN_WALL, BlockClass.GEO_BLOCK, BlockClass.DEAD_CONTENT}
RETRYABLE = {BlockClass.RATE_LIMITED, BlockClass.TRANSIENT, BlockClass.TLS_BLOCK}


def login_url(url):
    return bool(re.search(r"/(?:login|signin|sign-in)(?:[./]|$)", urlsplit(url).path, re.I))


def http_class(code, url="", *, headers=None, body=b"", authenticated=False, redirected=False):
    headers = headers or {}
    sample = body[:65536].lower()
    if code == 429 or (code == 403 and b"does not provide free scraping resources for agents" in sample):
        return BlockClass.RATE_LIMITED
    if headers.get("cf-mitigated") == "challenge" or (code in {403, 503} and any(
        marker in sample for marker in (b"/cdn-cgi/challenge-platform/", b'id="challenge-form"',
                                        b"prove your humanity", b"enable javascript and cookies to continue")
    )):
        return BlockClass.JS_CHALLENGE
    if code == 451 or (code == 403 and any(
        marker in sample for marker in (b"not available in your country", b"not available in your region",
                                        b"unavailable in your country", b"geo-restricted")
    )):
        return BlockClass.GEO_BLOCK
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    reddit_json = (host == "reddit.com" or host.endswith(".reddit.com")) and parsed.path.endswith(".json")
    if (redirected and login_url(url)) or (code == 403 and (login_url(url) or authenticated or reddit_json)):
        return BlockClass.LOGIN_WALL
    if code in {401, 404, 410}:
        return BlockClass.DEAD_CONTENT
    return BlockClass.TRANSIENT


def transport_class(exc):
    if isinstance(exc, requests.exceptions.Timeout):
        return BlockClass.TRANSIENT
    if isinstance(exc, (requests.exceptions.SSLError, ConnectionResetError)) or re.search(
        r"(?i)\b(?:ssl|tls)\b|connection reset", str(exc)
    ):
        return BlockClass.TLS_BLOCK
    return BlockClass.TRANSIENT


class FetchError(RuntimeError):
    def __init__(self, message, *, code=None, block_class=None, unavailable=False, retry_after=None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        self.block_class = block_class or (
            BlockClass.DEAD_CONTENT if unavailable else http_class(code)
        )

    @property
    def unavailable(self):
        return self.block_class in UNAVAILABLE


class PlatformParked(RuntimeError):
    def __init__(self, platform, until, block_class):
        super().__init__(f"{platform} deferred for {max(0, math.ceil(until - time.monotonic()))} seconds")
        self.platform = platform
        self.until = until
        self.block_class = block_class


@dataclass
class Bucket:
    ready: float = 0.0
    success_rate: float = 1.0


def diagnostic(message):
    text = re.sub(r"https?://[^\s\[\]<>]+", "[URL]", str(message))
    return " ".join(text.split())[:400]


class Network:
    def __init__(self, settings):
        self.settings = settings
        net = settings.get("net", {})
        self.profiles = net.get("impersonate", IMPERSONATIONS)
        self.random = random.Random(net.get("seed"))
        self.concurrency = net.get("concurrency", 4)
        self.wait_ceiling = net.get("retry_wait_ceiling_seconds", settings["retry"]["max_seconds"])
        self.slot = BoundedSemaphore(self.concurrency)
        self.browser_slot = Lock()
        self.media_slot = Lock()
        self.state_lock = Lock()
        self.buckets = {}
        self.service_ready = {}
        self.cooldowns = {}
        self.parks = {}
        self.active_rung = ContextVar("active_rung", default=None)
        self.rung_failures = Counter()
        self.broken_rungs = {}
        self.apify_remaining = Decimal(0)
        self.apify_claim = None
        self.manifest = RunManifest()

    @contextmanager
    def rung(self, platform, lane):
        token = self.active_rung.set((platform, lane))
        try:
            yield
        finally:
            self.active_rung.reset(token)

    def attempts(self):
        return 1 if self.active_rung.get() else self.settings["retry"]["attempts"]

    def fail_rung(self, platform, lane, block):
        key = (platform, lane, block)
        with self.state_lock:
            self.rung_failures[key] += 1
            if self.rung_failures[key] >= 2:
                self.broken_rungs[platform, lane] = block

    def reserve_apify(self, limit, item):
        with self.state_lock:
            try:
                amount = Decimal(str(limit)) if limit is not None else self.apify_remaining
            except InvalidOperation:
                raise FetchError("Apify max_charge_usd must be a dollar amount") from None
            if not amount.is_finite() or not 0 < amount <= self.apify_remaining:
                raise FetchError("Apify run has insufficient spend budget")
            if not item.item_id or self.apify_claim is None:
                raise FetchError("Apify requires a stable item ID and a writable ledger")
            if not self.apify_claim(item):
                raise FetchError("Apify already attempted this item")
            self.apify_remaining -= amount
            return str(amount)

    def request(self, url, headers, data, timeout, max_bytes, *, lane, impersonate=None):
        profile = impersonate or self.random.choice(self.profiles)
        deadline = time.monotonic() + timeout
        original = url
        for hop in range(11):
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
                raise FetchError("Expected an HTTP(S) URL without URL credentials")
            body = bytearray()
            received = 0

            def receive(chunk):
                nonlocal received
                received += len(chunk)
                body.extend(chunk[:max_bytes + 1 - len(body)])
                return CURL_WRITEFUNC_ERROR if len(body) > max_bytes else len(chunk)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise requests.exceptions.Timeout("Redirect deadline exceeded")
            started = time.monotonic()
            try:
                response = requests.request(
                    "GET" if data is None else "POST", url, headers=headers, data=data,
                    content_callback=receive, impersonate=profile, allow_redirects=False,
                    timeout=remaining, verify=certifi.where(),
                )
            except requests.exceptions.RequestException as exc:
                if len(body) <= max_bytes or exc.response is None:
                    code = exc.response.status_code if exc.response is not None else None
                    self.manifest.http(lane, code, transport_class(exc), time.monotonic() - started, received)
                    raise
                response = exc.response
            code = response.status_code
            block = http_class(code, response.url, headers=response.headers, body=bytes(body[:65536]),
                               redirected=response.url != original,
                               authenticated=any(key.casefold() in SENSITIVE_HEADERS for key in headers))
            if 200 <= code < 400 and block == BlockClass.TRANSIENT:
                block = None
            self.manifest.http(lane, code, block, time.monotonic() - started, received)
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
        key = self.pacing_key(service)
        platform = key[0]
        floor = self.settings["rate_seconds"].get(service, 2)
        while True:
            with self.state_lock:
                now = time.monotonic()
                parked = self.parks.get(platform)
                if parked and parked.until > now:
                    raise PlatformParked(platform, parked.until, parked.block_class)
                bucket = self.buckets.setdefault(key, Bucket())
                ready = max(bucket.ready, self.service_ready.get(service, 0), self.cooldowns.get(platform, 0))
                if ready <= now:
                    interval = floor * (1 + 2 * (1 - bucket.success_rate) + self.random.uniform(0, 0.12))
                    bucket.ready = now + interval
                    self.service_ready[service] = now + floor
                    return
            time.sleep(ready - now)

    def pacing_key(self, service):
        platform, lane = self.active_rung.get() or (service, service)
        if service in {"fetch", "pullpush", "reddit_oauth", "youtube_api", "apify"}:
            lane = service
        proxy = self.settings.get("net", {}).get("proxy_id") if lane == "proxy" else None
        return platform, lane, proxy

    def park_for(self, platform):
        with self.state_lock:
            parked = self.parks.get(platform)
            return parked if parked and parked.until > time.monotonic() else None

    def outcome(self, service, success):
        with self.state_lock:
            bucket = self.buckets.setdefault(self.pacing_key(service), Bucket())
            bucket.success_rate = 0.8 * bucket.success_rate + 0.2 * success

    def backoff(self, service, attempt, retry_after=None, *, block_class=BlockClass.TRANSIENT):
        rules = self.settings["retry"]
        delay = min(rules["max_seconds"], rules["base_seconds"] * 2**attempt)
        wait = 0
        if retry_after:
            try:
                wait = float(retry_after)
            except ValueError:
                try:
                    wait = parsedate_to_datetime(retry_after).timestamp() - time.time()
                except (TypeError, ValueError, OverflowError):
                    pass
        if not math.isfinite(wait):
            wait = 0
        key = self.pacing_key(service)
        platform = key[0]
        until = time.monotonic() + max(delay, wait)
        if block_class == BlockClass.RATE_LIMITED:
            self.manifest.rate_limit(max(delay, wait), wait > self.wait_ceiling)
        with self.state_lock:
            bucket = self.buckets.setdefault(key, Bucket())
            bucket.ready = max(bucket.ready, until)
            if wait > 0:
                self.cooldowns[platform] = max(self.cooldowns.get(platform, 0), until)
            if wait > self.wait_ceiling:
                parked = PlatformParked(platform, self.cooldowns[platform], block_class)
                self.parks[platform] = parked
                raise parked
        return True

    def get(self, url, service, *, headers=None, payload=None, form=None, timeout=None, max_bytes=8_000_000):
        headers = dict(headers or {})
        if urlsplit(url).hostname == "oauth.reddit.com" or form is not None:
            headers.setdefault("User-Agent", self.settings["auth"]["reddit_user_agent"])
        if payload is not None:
            headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode() if payload is not None else None
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urlencode(form).encode()
        attempts = self.attempts() if data is None else 1
        _, lane, _ = self.pacing_key(service)
        for attempt in range(attempts):
            self.pace(service)
            if self.active_rung.get() is None or lane in {"youtube_api", "reddit_oauth"}:
                self.manifest.attempt(lane)
            try:
                profile = "chrome" if service == "pullpush" and "chrome" in self.profiles else None
                with self.slot:
                    body, response = self.request(url, headers, data, timeout or self.settings["http_timeout"],
                                                  max_bytes, lane=lane, impersonate=profile)
            except (requests.exceptions.RequestException, OSError) as exc:
                self.outcome(service, False)
                if attempt + 1 < attempts and self.backoff(service, attempt):
                    continue
                raise FetchError(f"Network error: {diagnostic(exc)}", block_class=transport_class(exc)) from None
            code = response.status_code
            block = http_class(code, response.url, headers=response.headers, body=body,
                               redirected=response.url != url,
                               authenticated=any(key.casefold() in SENSITIVE_HEADERS for key in headers))
            if 200 <= code < 300 and block == BlockClass.TRANSIENT:
                self.outcome(service, True)
                content = Message()
                if content_type := response.headers.get("Content-Type"):
                    content["Content-Type"] = content_type
                return body, response.url, content.get_content_type()
            self.outcome(service, False)
            if block == BlockClass.RATE_LIMITED or code == 408 or (500 <= code < 600 and block in RETRYABLE):
                retry_after = response.headers.get("Retry-After")
                if service == "pullpush" and block == BlockClass.RATE_LIMITED and not retry_after:
                    retry_after = "240"
                retry_allowed = self.backoff(service, attempt, retry_after, block_class=block)
                if attempt + 1 < attempts and retry_allowed:
                    continue
            raise FetchError(f"HTTP {code}", code=code, block_class=block)

    def json(self, url, service, **options):
        body, final, _ = self.get(url, service, **options)
        try:
            return json.loads(body), final
        except (ValueError, UnicodeError):
            raise FetchError("Expected a JSON response") from None


def apify_token():
    return os.environ.get("APIFY_TOKEN", "").strip()
