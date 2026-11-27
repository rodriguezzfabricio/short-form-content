"""Public page extraction and an on-demand Playwright/CDP fetcher."""
from contextlib import contextmanager
import json
from urllib.parse import urlsplit

from .network import BlockClass, FetchError, diagnostic, http_class, transport_class

def web_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise ValueError("Expected an HTTP(S) URL without URL credentials")
    return url


@contextmanager
def browser_tab(settings, endpoint):
    from playwright.sync_api import sync_playwright

    timeout = int(settings["browser"]["timeout_seconds"] * 1000)
    with sync_playwright() as driver:
        if endpoint:
            remote = driver.chromium.connect_over_cdp(endpoint, timeout=timeout)
            page = remote.contexts[0].new_page()
            try:
                yield page, timeout
            finally:
                page.close()
        elif profile := settings["browser"].get("profile_dir"):
            context = driver.chromium.launch_persistent_context(
                profile, executable_path=settings["bin"]["chrome"], timeout=timeout)
            try:
                yield context.new_page(), timeout
            finally:
                context.close()
        else:
            browser = driver.chromium.launch(executable_path=settings["bin"]["chrome"], timeout=timeout)
            try:
                yield browser.new_page(), timeout
            finally:
                browser.close()


def browser_fetch(settings, url, endpoint=""):
    from playwright.sync_api import Error, TimeoutError

    try:
        with browser_tab(settings, endpoint) as (page, timeout):
            response = page.goto(web_url(url), wait_until="domcontentloaded", timeout=timeout)
            headers = response.headers if response else {}
            code = response.status if response else 0
            block = http_class(code, page.url, headers=headers, redirected=page.url != url)
            challenge = (
                'form#challenge-form, #challenge-running, script[src*="/cdn-cgi/challenge-platform/"]'
            )
            if block == BlockClass.JS_CHALLENGE or page.locator(challenge).count():
                try:
                    page.wait_for_function(
                        "selector => !document.querySelector(selector) && document.readyState !== 'loading'",
                        arg=challenge, timeout=timeout,
                    )
                except TimeoutError:
                    raise FetchError("Browser verification remained active", code=code,
                                     block_class=BlockClass.JS_CHALLENGE) from None
            elif code >= 400 or block == BlockClass.LOGIN_WALL:
                raise FetchError(f"Browser HTTP {code}", code=code, block_class=block,
                                 retry_after=headers.get("retry-after"))
            if "json" in headers.get("content-type", ""):
                return response.body(), page.url, "application/json"
            if urlsplit(url).hostname in {"www.reddit.com", "reddit.com"}:
                try:
                    page.locator("shreddit-post").first.wait_for(state="attached", timeout=min(6000, timeout))
                except TimeoutError:
                    pass
            return page.content().encode(), page.url, "text/html"
    except Error as exc:
        raise FetchError(f"Playwright: {diagnostic(str(exc).splitlines()[0])}",
                         block_class=transport_class(exc)) from None


def page_data(network, settings, url, *, service="fetch", browser=False, endpoint=""):
    web_url(url)
    if browser or endpoint:
        attempts = network.attempts()
        for attempt in range(attempts):
            network.pace(service)
            try:
                with network.browser_slot, network.slot:
                    result = browser_fetch(settings, url, endpoint)
                network.outcome(service, True)
                return result
            except FetchError as exc:
                network.outcome(service, False)
                if exc.code not in {403, 429, 500, 502, 503, 504}:
                    raise
                network.backoff(service, attempt, exc.retry_after, block_class=exc.block_class)
                if attempt + 1 == attempts:
                    raise
    return network.get(url, service)


def cleaned_page(network, settings, url, *, browser=False, endpoint=""):
    service = "reddit" if (urlsplit(url).hostname or "").split(".")[-2:] == ["reddit", "com"] else "fetch"
    body, final, content_type = page_data(network, settings, url, service=service, browser=browser, endpoint=endpoint)
    if content_type == "application/json":
        json.loads(body)
        return body.decode().rstrip()
    from trafilatura import extract

    markdown = extract(body, url=final, output_format="markdown", include_links=True, include_tables=True)
    if not markdown:
        raise FetchError("No article text found on the returned page")
    return markdown


def html_tree(body):
    from lxml import html

    try:
        return html.fromstring(body)
    except (ValueError, TypeError) as exc:
        raise FetchError(f"Invalid HTML: {diagnostic(exc)}") from None


def assigned_json(body, marker):
    text = body.decode("utf-8", errors="replace")
    start = text.find(marker)
    if start >= 0:
        try:
            return json.JSONDecoder().raw_decode(text[start + len(marker):].lstrip())[0]
        except ValueError:
            pass
    return {}


def script_json(tree, script_id):
    scripts = tree.xpath("//script[@id=$id]/text()", id=script_id)
    if scripts:
        try:
            return json.loads(scripts[0])
        except ValueError:
            pass
    return {}
