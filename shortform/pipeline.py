"""Combine local fallback, optional API enrichment, and per-item observations."""
from dataclasses import dataclass
from functools import partial
from concurrent.futures import ThreadPoolExecutor, as_completed

from .core import timestamp
from .features import probe_duration
from .ledger import SCHEMA
from .media import analyze
from .network import BlockClass, FetchError, PlatformParked, RETRYABLE, UNAVAILABLE, apify_token, diagnostic
from .sources import Result, apify, instaloader, public_page, pullpush, reddit_json, reddit_oembed, video_oembed, yt_dlp
from .youtube_api import YouTubeAPI, fields


def build_record(item):
    record = dict.fromkeys(SCHEMA)
    record.update(platform=item.platform, item_id=item.item_id, canonical_url=item.url,
                  source_url=item.source_url, sampled_at=timestamp(now=True), extractor_path=[], issues=[])
    return record


def fill(record, values, *, overwrite=()):
    for key, value in values.items():
        if key in record and value is not None and (record[key] is None or key in overwrite):
            record[key] = value


def attempt(record, source, method, *, track=True):
    record["extractor_path"].append(source)
    if track:
        record["attempt"] = (record["attempt"] or 0) + 1
    try:
        result = method()
    except (FetchError, ValueError, TypeError, KeyError, IndexError, AttributeError, OSError) as exc:
        block = getattr(exc, "block_class", BlockClass.EXTRACTOR_ROT)
        record["issues"].append({"source": source, "message": diagnostic(exc), "block_class": block})
        if track and (record["lane"] is None or record["block_class"] not in UNAVAILABLE):
            record.update(lane=source, block_class=block)
        return None
    if track:
        record.update(lane=source, block_class=None)
    return result


@dataclass(frozen=True)
class Rung:
    name: str
    extract: object
    budget: int = 2
    breadcrumb: bool = False


def proxy_unconfigured(*args):
    raise FetchError("Proxy transport is unconfigured")


def local_sources(item, settings, browser):
    auth = settings["auth"]
    pages = []
    if browser:
        pages.append(Rung(f"playwright-{item.platform}", partial(public_page, browser=True)))
    if item.platform == "instagram" and auth["instagram_username"] and auth["instagram_session"]:
        pages.insert(0, Rung("instaloader", instaloader))
    if item.platform in auth["cookie_jars"]:
        pages.insert(0, Rung("cookie-jar", partial(yt_dlp, cookies=True)))
    if settings["net"]["proxy_id"]:
        pages.append(Rung("proxy", proxy_unconfigured, 0))
    if item.platform == "reddit":
        return [
            Rung("reddit-json", reddit_json), Rung("pullpush", pullpush, 1), Rung("yt-dlp", yt_dlp),
            Rung("reddit-oembed", reddit_oembed, 1, breadcrumb=True), *pages,
        ]
    chain = [Rung("yt-dlp", yt_dlp)]
    if item.platform in {"youtube", "tiktok"}:
        chain.extend([Rung(f"{item.platform}-oembed", video_oembed, 1, breadcrumb=True),
                      Rung(f"{item.platform}-page", public_page)])
    return chain + pages


def should_try(platform, rung, record, result, args):
    if result is None:
        return True
    if rung.breadcrumb:
        return platform != "reddit" and any(record[key] is None for key in ("title", "creator_handle"))
    missing_media = ((args.transcribe or args.features) and result.audio is None
                     or (args.features or args.keep_video) and result.video is None)
    if platform == "reddit":
        return missing_media
    if platform in {"instagram", "tiktok"}:
        important = ("creator_followers", "views", "duration_seconds", "sound_name")
        return missing_media or any(record[key] is None for key in important)
    return missing_media


def try_rung(record, rung, item, settings, network, *, won=False):
    key = (item.platform, rung.name)
    if block := network.broken_rungs.get(key):
        record["issues"].append({"source": rung.name, "block_class": block, "message": "Run breaker is open"})
        if not (won or rung.breadcrumb) and record["lane"] is None:
            record.update(lane=rung.name, block_class=block)
        return None
    budget = settings["net"]["attempt_budgets"].get(rung.name, rung.budget)
    if rung.name == "apify":
        budget = min(1, budget)
    for _ in range(budget):
        network.manifest.attempt(rung.name)
        track = not (won or rung.breadcrumb)
        if not track:
            record["attempt"] = (record["attempt"] or 0) + 1
        try:
            with network.rung(*key):
                result = attempt(record, rung.name, lambda: rung.extract(item, settings, network), track=track)
        except PlatformParked as exc:
            network.fail_rung(*key, exc.block_class)
            raise
        if result is not None:
            return result
        block = record["issues"][-1]["block_class"]
        network.fail_rung(*key, block)
        if block not in RETRYABLE or key in network.broken_rungs:
            break
    return None


def collect_local(item, settings, network, args):
    record = build_record(item)
    result = None
    breadcrumbs = {}
    use_browser = args.browser or any(settings["browser"].get(key) for key in ("cdp_endpoint", "profile_dir"))
    for rung in local_sources(item, settings, use_browser):
        if not should_try(item.platform, rung, record, result, args):
            continue
        prior_class = record["block_class"]
        latest = try_rung(record, rung, item, settings, network, won=result is not None)
        if latest is None:
            if record["block_class"] == BlockClass.DEAD_CONTENT:
                break
            continue
        if rung.breadcrumb:
            breadcrumbs.update({key: value for key, value in latest.fields.items()
                                if key in {"title", "creator_handle", "thumbnail_url"}})
            continue
        fill(record, latest.fields, overwrite={"canonical_url"})
        if rung.name == "pullpush":
            record["block_class"] = prior_class
            record["issues"].append({"source": "pullpush", "message": "Archived snapshot. Counts can be stale."})
        if result is None:
            result = latest
        else:
            result.audio = result.audio or latest.audio
            result.video = result.video or latest.video
    return record, result, breadcrumbs


def youtube_enrichment(group, settings, network):
    api = YouTubeAPI(settings, network)
    ids = [item.item_id for item in group if item.platform == "youtube"]
    if not api.key or not ids:
        return {}, {}, []
    issues = []
    videos, channels = {}, {}
    try:
        videos = api.videos(ids)
    except (FetchError, ValueError, KeyError, TypeError) as exc:
        issues.append({"source": "youtube-data-api", "message": f"videos.list: {diagnostic(exc)}",
                       "block_class": getattr(exc, "block_class", BlockClass.EXTRACTOR_ROT)})
    if videos:
        try:
            channels = api.channels(row.get("snippet", {}).get("channelId") for row in videos.values())
        except (FetchError, ValueError, KeyError, TypeError) as exc:
            issues.append({"source": "youtube-data-api", "message": f"channels.list: {diagnostic(exc)}",
                           "block_class": getattr(exc, "block_class", BlockClass.EXTRACTOR_ROT)})
    return videos, channels, issues


def harvest(group, settings, network, args):
    with network.rung("youtube", "youtube-data-api"):
        videos, channels, api_issues = youtube_enrichment(group, settings, network)
    for item in group:
        record, result, breadcrumbs = collect_local(item, settings, network, args)
        if item.platform == "youtube" and settings["auth"]["youtube_api_key"]:
            record["extractor_path"].append("youtube-data-api")
            record["issues"].extend(api_issues)
            video = videos.get(item.item_id)
            if video:
                channel = channels.get(video.get("snippet", {}).get("channelId"), {})
                fill(record, fields(video, channel), overwrite={
                    "published_at", "views", "likes", "comments_count", "creator_followers",
                })
                result = result or Result({})
                record.update(lane="youtube-data-api", block_class=None)
            elif not api_issues:
                record["issues"].append({"source": "youtube-data-api", "message": "Public video absent from videos.list"})
        if (result is None and record["block_class"] != BlockClass.DEAD_CONTENT
                and network.apify_remaining > 0 and apify_token()):
            result = try_rung(record, Rung("apify", apify, 1), item, settings, network)
            if result is not None:
                fill(record, result.fields, overwrite={"canonical_url"})
        fill(record, breadcrumbs)
        if thumbnail := breadcrumbs.get("thumbnail_url"):
            record["thumbnail_url"] = thumbnail
        if result is not None and item.platform == "instagram" and record["duration_seconds"] is None and result.video:
            def duration_probe():
                network.pace(item.platform)
                return probe_duration(settings, result.video)

            duration = attempt(record, "ffprobe-duration", duration_probe, track=False)
            record["duration_seconds"] = duration
        stable_id = record["item_id"]
        record["item_key"] = f"id:{stable_id}" if stable_id else f'url:{record["canonical_url"]}'
        record["status"] = ("ok" if result is not None else
                            "unavailable" if record["block_class"] in UNAVAILABLE else "failed")
        if result is not None and (args.transcribe or args.features or args.keep_video):
            with network.media_slot:
                analyze(record, result, settings, network, words=args.transcribe, features=args.features,
                        keep_video=args.keep_video)
        yield record


def schedule_group(group, settings, network, args, executor):
    by_platform = {}
    for item in group:
        by_platform.setdefault(item.platform, []).append(item)

    def collect(items):
        records = []
        parked = network.park_for(items[0].platform)
        if parked is None:
            try:
                for record in harvest(items, settings, network, args):
                    records.append(record)
            except PlatformParked as exc:
                parked = exc
        return records, items[len(records):], parked

    jobs = [executor.submit(collect, items) for items in by_platform.values()]
    for job in as_completed(jobs):
        yield job.result()
