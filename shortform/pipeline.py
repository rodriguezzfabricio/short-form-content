"""Combine local fallback, optional API enrichment, and per-item observations."""
from .core import timestamp
from .features import analyze, probe_duration
from .ledger import SCHEMA
from .network import BlockClass, FetchError, UNAVAILABLE, apify_token, diagnostic
from .sources import Result, apify, instaloader, public_page, reddit_json, reddit_oembed, yt_dlp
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


def local_sources(item, browser):
    if item.platform == "reddit":
        return [
            ("reddit-json", reddit_json), ("yt-dlp", yt_dlp),
            *([("playwright-reddit", lambda i, s, n: public_page(i, s, n, browser=True))] if browser else []),
            ("reddit-oembed", reddit_oembed),
        ]
    chain = [("yt-dlp", yt_dlp)]
    if item.platform == "instagram":
        chain.append(("instaloader", instaloader))
    else:
        chain.append((f"{item.platform}-page", public_page))
    if browser:
        chain.append((f"playwright-{item.platform}", lambda i, s, n: public_page(i, s, n, browser=True)))
    return chain


def should_try(platform, name, record, result, args):
    if result is None:
        return True
    if name == "reddit-oembed":
        return False
    missing_media = ((args.transcribe or args.features) and result.audio is None
                     or (args.features or args.keep_video) and result.video is None)
    if platform == "reddit":
        return missing_media
    if platform in {"instagram", "tiktok"}:
        important = ("creator_followers", "views", "duration_seconds", "sound_name")
        return missing_media or any(record[key] is None for key in important)
    return missing_media


def collect_local(item, settings, network, args):
    record = build_record(item)
    result = None
    use_browser = args.browser or bool(settings["browser"]["cdp_endpoint"])
    for name, extractor in local_sources(item, use_browser):
        if not should_try(item.platform, name, record, result, args):
            continue
        latest = attempt(record, name, lambda: extractor(item, settings, network))
        if latest is not None:
            fill(record, latest.fields, overwrite={"canonical_url"})
            if result is None:
                result = latest
            else:
                result.audio = result.audio or latest.audio
                result.video = result.video or latest.video
    if result is not None:
        record["block_class"] = None
    return record, result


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
        issues.append(f"videos.list: {diagnostic(exc)}")
    if videos:
        try:
            channels = api.channels(row.get("snippet", {}).get("channelId") for row in videos.values())
        except (FetchError, ValueError, KeyError, TypeError) as exc:
            issues.append(f"channels.list: {diagnostic(exc)}")
    return videos, channels, issues


def harvest(group, settings, network, args):
    videos, channels, api_issues = youtube_enrichment(group, settings, network)
    for item in group:
        record, result = collect_local(item, settings, network, args)
        if item.platform == "youtube" and settings["auth"]["youtube_api_key"]:
            record["extractor_path"].append("youtube-data-api")
            record["issues"].extend({"source": "youtube-data-api", "message": message} for message in api_issues)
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
        if result is None and apify_token():
            result = attempt(record, "apify", lambda: apify(item, settings, network))
            if result is not None:
                fill(record, result.fields, overwrite={"canonical_url"})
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
            analyze(record, result, settings, network, words=args.transcribe, features=args.features,
                    keep_video=args.keep_video)
        yield record
