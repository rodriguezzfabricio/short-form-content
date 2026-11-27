"""Bash-friendly short-form research commands."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from functools import partial
import json
from itertools import islice
from pathlib import Path
import sqlite3
import sys

from .collections import expand
from .core import Collection, config, identify
from .ledger import aggregates, connect, json_string, latest, time_series, upsert
from .network import FetchError, Network, PlatformParked, diagnostic
from .pages import cleaned_page
from .pipeline import schedule_group
from .queue import claim, claim_apify, defer, drain_lock, enqueue, pending_count, recover_inflight
from .sources import subreddit_about
from .youtube_api import YouTubeAPI

PLATFORMS = ("youtube", "tiktok", "instagram", "reddit")


def arguments():
    parser = argparse.ArgumentParser(prog="sf")
    parser.add_argument("--config", help="TOML overrides (default config.local.toml if present)")
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("harvest", help="Harvest items or expand a collection as JSON Lines")
    source = collect.add_mutually_exclusive_group()
    source.add_argument("url", nargs="?")
    source.add_argument("--batch", metavar="FILE", help="TXT or JSONL file of URLs")
    collect.add_argument("--dry-run", action="store_true", help="Print records without opening SQLite")
    collect.add_argument("--limit", type=int, help="Cap items processed from a batch or collection")
    collect.add_argument("--transcribe", action="store_true", help="Extract word timings with Whisper")
    collect.add_argument("--features", action="store_true", help="Measure cuts, integrated LUFS, and silence")
    collect.add_argument("--keep-video", action="store_true", help="Save media only when explicitly requested")
    collect.add_argument("--browser", action="store_true", help="Allow local Chrome/CDP page fallback")
    collect.add_argument("--apify-max-usd", help="Per-run maximum Apify spend in USD")
    read = commands.add_parser("query", help="Read the SQLite ledger as JSON Lines")
    queries = read.add_subparsers(dest="query", required=True)
    recent = queries.add_parser("latest")
    recent.add_argument("--platform", choices=PLATFORMS)
    history = queries.add_parser("series")
    history.add_argument("platform", choices=PLATFORMS)
    history.add_argument("item_id")
    niche = queries.add_parser("aggregate")
    niche.add_argument("by", choices=("hashtag", "creator"))
    pages = commands.add_parser("fetch", help="Clean a page to Markdown, or pass through JSON")
    pages.add_argument("url")
    browser = pages.add_mutually_exclusive_group()
    browser.add_argument("--browser", action="store_true", help="Render a page with local Chrome")
    browser.add_argument("--cdp", help="Use a running, user-controlled Chrome/CDP endpoint")
    about = commands.add_parser("reddit-about", help="Fetch Reddit subreddit metadata")
    about.add_argument("subreddit")
    listing = commands.add_parser("youtube-uploads", help="List channel uploads via the optional official API")
    listing.add_argument("channel")
    listing.add_argument("--limit", type=int, default=50)
    return parser.parse_args()


def input_urls(args):
    if args.url:
        yield args.url, None
        return
    path = Path(args.batch).expanduser()
    jsonl = path.suffix.casefold() == ".jsonl"
    with path.open(encoding="utf-8-sig") as stream:
        for line_number, text in enumerate(stream, 1):
            text = text.strip()
            if not text or (not jsonl and text.startswith("#")):
                continue
            try:
                value = json.loads(text) if jsonl else text
                url = value.get("url") if isinstance(value, dict) else value
                if not isinstance(url, str):
                    raise ValueError("Expected a URL string or an object with a URL")
                yield url, f"{path}:{line_number}"
            except (ValueError, TypeError) as exc:
                yield exc, f"{path}:{line_number}"


def input_items(args, settings, network, *, enqueue_all=False):
    remaining = None if enqueue_all else args.limit
    for value, position in input_urls(args):
        try:
            if isinstance(value, Exception):
                raise value
            source = identify(value)
            if isinstance(source, Collection):
                limit = remaining if remaining is not None else (args.limit or 50)
                items = expand(source, settings, network, limit, browser=args.browser)
            else:
                items = (source,)
            for item in items:
                yield item
                if remaining is not None:
                    remaining -= 1
                    if not remaining:
                        return
        except (FetchError, ValueError, TypeError, PlatformParked) as exc:
            if position is None:
                raise
            yield f"{position}: {diagnostic(exc)}"


def do_harvest(args, settings, network):
    if args.apify_max_usd is not None:
        try:
            network.apify_remaining = Decimal(args.apify_max_usd)
        except InvalidOperation:
            raise ValueError("--apify-max-usd must be a positive dollar amount") from None
        if not network.apify_remaining.is_finite() or network.apify_remaining <= 0:
            raise ValueError("--apify-max-usd must be a positive dollar amount")
        if args.dry_run:
            raise ValueError("--apify-max-usd requires a writable ledger")
    if args.limit is not None and args.limit < 1:
        raise ValueError("--limit must be positive")
    if args.dry_run and not (args.url or args.batch):
        raise ValueError("--dry-run requires a URL or --batch")
    database = settings["database"]
    if not args.dry_run:
        network.apify_claim = partial(claim_apify, database)
    queued = not args.dry_run and not args.url
    code = 0
    context = nullcontext() if args.dry_run else connect(database, writable=True)
    lock = drain_lock(database) if queued else nullcontext()
    deferred = {}

    def valid_items():
        nonlocal code
        for item in input_items(args, settings, network, enqueue_all=queued):
            if isinstance(item, str):
                print(item, file=sys.stderr)
                code = 1
            else:
                yield item

    with lock, context as conn, ThreadPoolExecutor(max_workers=network.concurrency) as executor:
        size = 50 if settings["auth"]["youtube_api_key"] else 12
        if queued:
            recover_inflight(conn)
            if args.batch:
                enqueue(conn, valid_items())
        items = iter(valid_items())
        remaining_limit = args.limit
        while remaining_limit is None or remaining_limit > 0:
            chunk = size if remaining_limit is None else min(size, remaining_limit)
            group = claim(conn, chunk) if queued else list(islice(items, chunk))
            if not group:
                break
            if remaining_limit is not None:
                remaining_limit -= len(group)
            for records, remaining, parked in schedule_group(group, settings, network, args, executor):
                if parked:
                    if queued:
                        defer(conn, remaining, parked)
                    count = deferred.get(parked.platform, (0, parked))[0]
                    deferred[parked.platform] = (count + len(remaining), parked)
                for record in records:
                    if conn is not None:
                        queue_key = identify(record["source_url"]).key if queued else None
                        upsert(conn, record, queue_key=queue_key)
                    print(json_string(record), flush=True)
                    if record["status"] != "ok" or collect_failed_features(record, args):
                        code = 1
        if queued and (pending := pending_count(conn)):
            print(f"sf: {pending} queued items pending", file=sys.stderr)
    for count, parked in deferred.values():
        print(f"sf: {parked} ({count} pending)", file=sys.stderr)
    return code


def collect_failed_features(record, args):
    sources = {issue["source"] for issue in record["issues"]}
    if args.transcribe and record["transcript_words"] is None:
        return True
    if args.features and (record["scene_timestamps"] is None or record["silence_ratio"] is None):
        return True
    return args.keep_video and "retain-video" in sources


def main():
    args = arguments()
    network = None
    try:
        settings = config(args.config)
        if args.command == "query":
            with connect(settings["database"]) as conn:
                if args.query == "latest":
                    rows = latest(conn, args.platform)
                elif args.query == "series":
                    rows = time_series(conn, args.platform, args.item_id)
                else:
                    rows = aggregates(conn, args.by)
                for row in rows:
                    print(json_string(row))
            return 0
        network = Network(settings)
        if args.command == "harvest":
            return do_harvest(args, settings, network)
        if args.command == "fetch":
            endpoint = args.cdp or ("" if args.browser else settings["browser"]["cdp_endpoint"])
            print(cleaned_page(network, settings, args.url, browser=args.browser, endpoint=endpoint))
        elif args.command == "reddit-about":
            print(json_string(subreddit_about(args.subreddit, settings, network)))
        elif args.command == "youtube-uploads":
            if args.limit < 1:
                raise ValueError("--limit must be positive")
            for url in YouTubeAPI(settings, network).uploads(args.channel, args.limit):
                print(url)
        return 0
    except (FetchError, ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"sf: {diagnostic(exc)}", file=sys.stderr)
        return 2
    finally:
        if network is not None:
            try:
                network.manifest.write(settings["net"]["runs_dir"], args.command)
            except OSError as exc:
                print(f"sf: could not save run manifest ({diagnostic(exc)})", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
