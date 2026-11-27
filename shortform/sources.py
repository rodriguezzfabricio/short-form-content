"""Normalize platform metadata and keep temporary media URLs out of the ledger."""
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
import subprocess
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from .core import COUNTS, TEXT, Item, hashtags, identify, number, string, timestamp
from .network import BlockClass, FetchError, RETRYABLE, apify_token, diagnostic, login_url
from .pages import assigned_json, html_tree, page_data, script_json
from .reddit_auth import reddit_token


@dataclass
class Media:
    url: str
    headers: dict = field(default_factory=dict)


@dataclass
class Result:
    fields: dict
    audio: Media | None = None
    video: Media | None = None


def first(*values):
    return next((value for value in values if value is not None), None)


def normalized(**fields):
    for key in COUNTS:
        if key in fields:
            fields[key] = number(fields[key], integer=True)
    for key in TEXT:
        if key in fields:
            fields[key] = string(fields[key])
    if "published_at" in fields:
        fields["published_at"] = timestamp(fields["published_at"])
    if "duration_seconds" in fields:
        fields["duration_seconds"] = number(fields["duration_seconds"])
    return fields


def media(url, headers=None):
    if isinstance(url, str) and urlsplit(url).scheme in {"https", "http"}:
        return Media(url, headers or {})
    return None


def detected_identity(item, url=None, item_id=None):
    if url:
        try:
            identified = identify(url)
            if (isinstance(identified, Item) and identified.platform == item.platform and identified.item_id
                    and (not item.item_id or item.item_id == identified.item_id)):
                if item.platform == "youtube" and "/shorts/" in item.url:
                    return {"item_id": identified.item_id, "canonical_url": item.url}
                return {"item_id": identified.item_id, "canonical_url": identified.url}
        except ValueError:
            pass
    return {"item_id": item.item_id or item_id}


def yt_args(settings, platform, *, cookies=False, retries=1, playlist=False):
    auth = settings["auth"]
    args = [
        settings["bin"]["yt_dlp"], "--ignore-config", "--yes-playlist" if playlist else "--no-playlist", "--no-cache-dir",
        "--impersonate", "chrome",
        "--js-runtimes", f'deno:{settings["bin"]["deno"]}', "--socket-timeout", str(settings["http_timeout"]),
        "--retries", str(retries), "--extractor-retries", str(retries), "--retry-sleep", "http:exp=2:10",
        "--retry-sleep", "extractor:exp=2:10",
        "--sleep-requests", str(settings["rate_seconds"][platform]),
    ]
    if cookies and (jar := auth["cookie_jars"].get(platform)):
        args.extend(["--cookies", jar])
    return args


def extractor_class(error, *, source):
    if re.search(r"(?i)\b429\b|rate.?limit|too many requests", error):
        return BlockClass.RATE_LIMITED
    if re.search(r"(?i)timed? out|HTTP (?:error )?5\d\d", error):
        return BlockClass.TRANSIENT
    if re.search(r"(?i)geo.restrict|not available in your (?:country|region)|HTTP (?:error )?451", error):
        return BlockClass.GEO_BLOCK
    if re.search(r"(?i)\bdeleted\b|\bremoved\b|does not exist|HTTP (?:error )?(?:401|404|410)", error):
        return BlockClass.DEAD_CONTENT
    if re.search(r"(?i)\b(?:SSL|TLS)\b|connection reset", error):
        return BlockClass.TLS_BLOCK
    if source == "yt-dlp":
        return BlockClass.EXTRACTOR_ROT
    if re.search(r"(?i)private|login|log in|sign in|authentication|HTTP (?:error )?403", error):
        return BlockClass.LOGIN_WALL
    return BlockClass.EXTRACTOR_ROT


def subprocess_json(argv, settings, network, platform, *, source):
    attempts = network.attempts()
    for attempt in range(attempts):
        network.pace(platform)
        try:
            with network.slot:
                response = subprocess.run(argv, capture_output=True, text=True, timeout=settings["extract_timeout"])
        except subprocess.TimeoutExpired:
            error = "Extractor timed out"
        except OSError as exc:
            network.outcome(platform, False)
            raise FetchError(f"{source}: {diagnostic(exc)}", block_class=BlockClass.EXTRACTOR_ROT) from None
        else:
            if response.returncode == 0:
                try:
                    raw = json.loads(response.stdout)
                except ValueError:
                    network.outcome(platform, False)
                    raise FetchError("Extractor did not return a JSON record",
                                     block_class=BlockClass.EXTRACTOR_ROT) from None
                network.outcome(platform, True)
                return raw
            lines = response.stderr.strip().splitlines()
            error = next((line for line in reversed(lines) if "ERROR:" in line),
                         lines[-1] if lines else "Extractor returned an error")
        block = extractor_class(error, source=source)
        network.outcome(platform, False)
        if block in RETRYABLE:
            retry_after = re.search(r"(?i)retry[- ]after\s*[:=]?\s*(\d+)", error)
            network.backoff(platform, attempt, retry_after[1] if retry_after else None, block_class=block)
            if attempt + 1 < attempts:
                continue
        raise FetchError(diagnostic(error), block_class=block)


def yt_dlp(item, settings, network, *, cookies=False):
    options = ["--ignore-no-formats-error", "--dump-single-json", "--"] if item.platform == "reddit" else [
        "--ignore-no-formats-error", "--dump-json", "--",
    ]
    raw = subprocess_json(yt_args(settings, item.platform, cookies=cookies, retries=0) + options + [item.url],
                          settings, network, item.platform, source="yt-dlp")
    availability = raw.get("availability")
    if availability in {"private", "needs_auth", "subscriber_only", "premium_only"}:
        raise FetchError(f"yt-dlp availability is {availability}", block_class=BlockClass.EXTRACTOR_ROT)
    if item.platform == "reddit" and raw.get("extractor_key") != "Reddit":
        raise FetchError("yt-dlp resolved external media without Reddit post metadata",
                         block_class=BlockClass.EXTRACTOR_ROT)
    if item.platform == "reddit":
        post_id = raw.get("display_id") or (item.item_id if str(raw.get("id")) == item.item_id else None)
    else:
        post_id = str(raw["id"]) if raw.get("id") is not None else None
    if item.item_id and post_id and str(post_id) != item.item_id:
        raise FetchError("yt-dlp returned a different item ID", block_class=BlockClass.EXTRACTOR_ROT)
    if not (post_id and any(raw.get(key) is not None for key in ("timestamp", "title", "view_count", "formats"))):
        raise FetchError("yt-dlp returned no usable item metadata", block_class=BlockClass.EXTRACTOR_ROT)
    caption = string(raw.get("description"))
    handle = raw.get("uploader_id")
    title = first(raw.get("alt_title"), raw.get("title"))
    if item.platform == "tiktok":
        match = re.search(r"/@([^/]+)/", raw.get("webpage_url") or item.url)
        handle = (match[1] if match and match[1] != "_" and not match[1].startswith("MS4w") else None)
        # yt-dlp generates this title from the caption or the item ID.
        if isinstance(title, str) and (title.startswith("TikTok video #") or (caption and caption.startswith(title.rstrip("…")))):
            title = None
    if item.platform == "instagram":
        handle = raw.get("channel")
        if isinstance(title, str) and title.startswith("Video by "):
            title = None
    if item.platform == "reddit":
        handle = raw.get("uploader")
    fields = normalized(
        **detected_identity(item, raw.get("webpage_url"), post_id),
        published_at=raw.get("timestamp"), views=raw.get("view_count"),
        likes=raw.get("like_count") if item.platform != "reddit" else None, comments_count=raw.get("comment_count"),
        shares=raw.get("repost_count"), saves=raw.get("save_count"), duration_seconds=raw.get("duration"),
        title=title, caption=caption, hashtags=hashtags(caption, hashtags(string(title)) or None),
        sound_name=first(raw.get("track"), raw.get("music_track")), creator_handle=handle,
        creator_followers=raw.get("channel_follower_count"),
        subreddit=raw.get("channel_id") if item.platform == "reddit" else None,
    )
    video_raw = (raw.get("entries") or [raw])[0] or raw
    formats = video_raw.get("formats") or ([video_raw] if video_raw.get("url") else [])
    audio = [f for f in formats if f.get("acodec") not in {None, "none"} and f.get("url")]
    videos = [f for f in formats if f.get("vcodec") not in {None, "none"} and f.get("url")]
    if not audio and not videos:
        return Result(fields)
    audio_format = next((f for f in reversed(audio) if f.get("vcodec") == "none"), audio[-1] if audio else {})
    video_format = next((f for f in reversed(videos) if 0 < (f.get("height") or 0) <= 640),
                        videos[-1] if videos else {})
    return Result(fields, media(audio_format.get("url"), audio_format.get("http_headers")),
                  media(video_format.get("url"), video_format.get("http_headers")))


def instaloader(item, settings, network):
    if not item.item_id:
        raise FetchError("Instaloader needs a resolved shortcode")
    auth = settings["auth"]
    command = [settings["bin"]["instaloader_python"], "-m", "shortform.instagram", item.item_id]
    if auth["instagram_username"] and auth["instagram_session"]:
        command.extend(["--username", auth["instagram_username"], "--session", auth["instagram_session"]])
    if jar := auth["cookie_jars"].get("instagram"):
        command.extend(["--cookies", jar])
    raw = subprocess_json(command, settings, network, "instagram", source="Instaloader")
    return Result(normalized(**raw["fields"]), media(raw.get("video_url")), media(raw.get("video_url")))


def comment(body, **fields):
    return {**fields, "body": body[:2000], "truncated": len(body) > 2000}


def reddit_json(item, settings, network):
    token = reddit_token(settings, network)
    if not item.item_id:
        _, final, _ = network.get(item.url, "reddit")
        try:
            item = identify(final)
        except ValueError:
            raise FetchError("Reddit share URL did not resolve to an accessible post", unavailable=True) from None
        if not isinstance(item, Item) or not item.item_id:
            raise FetchError("Reddit share URL did not resolve to a post")
    parsed = urlsplit(item.url)
    subreddit = re.match(r"/r/([\w]+)(?:/|$)", parsed.path)
    host = "oauth.reddit.com" if token else "www.reddit.com"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    query = urlencode({"raw_json": 1, "limit": settings["reddit"]["comment_limit"], "depth": 1, "sort": "top"})
    url = urlunsplit(("https", host, parsed.path.rstrip("/") + "/.json", query, ""))
    listing, _ = network.json(url, "reddit", headers=headers)
    if not isinstance(listing, list) or not listing:
        raise FetchError("Reddit did not return a post listing")
    nodes = listing[0].get("data", {}).get("children") or []
    post = next((node["data"] for node in nodes if node.get("kind") == "t3"
                 and node.get("data", {}).get("id") == item.item_id), None)
    if post is None:
        raise FetchError("Reddit returned no matching post", unavailable=True)
    if post.get("removed_by_category") or post.get("selftext") in {"[removed]", "[deleted]"}:
        raise FetchError("Reddit reports that the post was removed or deleted", unavailable=True)
    comments = None
    if len(listing) > 1 and isinstance(listing[1].get("data", {}).get("children"), list):
        comments = []
        for node in listing[1]["data"]["children"]:
            data = node.get("data", {})
            body = data.get("body")
            if node.get("kind") == "t1" and isinstance(body, str) and body not in {"[removed]", "[deleted]"}:
                comments.append(comment(body, id=data.get("id"), author=data.get("author"),
                                        published_at=timestamp(data.get("created_utc"))))
    sub = post.get("subreddit") or (subreddit[1] if subreddit else None)
    video = (post.get("secure_media") or post.get("media") or {}).get("reddit_video") or {}
    stream = media(video.get("hls_url") or video.get("fallback_url"))
    score = post.get("score")
    path = post.get("permalink")
    return Result(normalized(
        **detected_identity(item, f"https://www.reddit.com{path}" if path else None),
        title=post.get("title"), caption=post.get("selftext"), published_at=post.get("created_utc"),
        hashtags=hashtags(string(post.get("selftext"))), creator_handle=None if post.get("author") == "[deleted]" else post.get("author"),
        comments_count=post.get("num_comments"), subreddit=sub, duration_seconds=video.get("duration"),
        reddit_score=score if type(score) is int else None, reddit_comments=comments,
    ), stream, stream)


def subreddit_about(name, settings, network):
    if not re.fullmatch(r"[\w]+", name, re.ASCII):
        raise ValueError("Invalid subreddit name")
    token = reddit_token(settings, network)
    host = "oauth.reddit.com" if token else "www.reddit.com"
    auth = {"Authorization": f"Bearer {token}"} if token else {}
    data, _ = network.json(f"https://{host}/r/{name}/about.json?raw_json=1", "reddit", headers=auth)
    return data.get("data", data)


def pullpush(item, settings, network):
    if not item.item_id:
        raise FetchError("PullPush needs a resolved Reddit post ID", block_class=BlockClass.EXTRACTOR_ROT)
    query = urlencode({"ids": item.item_id})
    raw, _ = network.json(f"https://api.pullpush.io/reddit/search/submission/?{query}", "pullpush")
    post = next((row for row in raw.get("data", []) if row.get("id") == item.item_id), None)
    if post is None:
        raise FetchError("PullPush has no archived snapshot for this post", block_class=BlockClass.EXTRACTOR_ROT)
    removed = post.get("selftext") in {"[removed]", "[deleted]"}
    caption = None if removed else string(post.get("selftext"))
    video = (post.get("secure_media") or post.get("media") or {}).get("reddit_video") or {}
    stream = media(video.get("hls_url") or video.get("fallback_url"))
    score = post.get("score")
    path = post.get("permalink")
    return Result(normalized(
        **detected_identity(item, f"https://www.reddit.com{path}" if path else None),
        title=post.get("title"), caption=caption, published_at=post.get("created_utc"),
        hashtags=hashtags(caption), creator_handle=None if post.get("author") == "[deleted]" else post.get("author"),
        comments_count=post.get("num_comments"), subreddit=post.get("subreddit"),
        duration_seconds=video.get("duration"), reddit_score=score if type(score) is int else None,
        retrieved_on=timestamp(now=True),
        digest=sha256(json.dumps(post, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
    ), stream, stream)


def tiktok_page(item, body, final):
    tree = html_tree(body)
    raw = script_json(tree, "__UNIVERSAL_DATA_FOR_REHYDRATION__")
    detail = raw.get("__DEFAULT_SCOPE__", {}).get("webapp.video-detail", {})
    post = detail.get("itemInfo", {}).get("itemStruct")
    if not post:
        entries = script_json(tree, "SIGI_STATE").get("ItemModule", {})
        resolved = detected_identity(item, final).get("item_id")
        post = entries.get(resolved)
    if not post or (item.item_id and str(post.get("id")) != item.item_id):
        block = (BlockClass.DEAD_CONTENT if detail.get("statusCode") in {10216, 10222, 10231, 10235}
                 else BlockClass.EXTRACTOR_ROT)
        raise FetchError("TikTok page exposed no matching video payload",
                         block_class=block)
    stats, author = post.get("stats") or post.get("statsV2") or {}, post.get("author") or {}
    author_stats, video = post.get("authorStats") or {}, post.get("video") or {}
    caption = string(post.get("desc"))
    created = number(post.get("createTime"))
    url = video.get("playAddr")
    headers = {"Referer": "https://www.tiktok.com/"}
    return Result(normalized(
        **detected_identity(item, final, str(post["id"])), caption=caption,
        published_at=created, views=stats.get("playCount"), likes=stats.get("diggCount"),
        comments_count=stats.get("commentCount"), shares=stats.get("shareCount"),
        saves=stats.get("collectCount"), duration_seconds=video.get("duration"),
        hashtags=hashtags(caption), sound_name=(post.get("music") or {}).get("title"),
        creator_handle=author.get("uniqueId") if isinstance(author, dict) else author,
        creator_followers=author_stats.get("followerCount"),
    ), media(url, headers), media(url, headers))


def youtube_page(item, body, final):
    data = assigned_json(body, "ytInitialPlayerResponse =")
    detail, micro = data.get("videoDetails") or {}, (data.get("microformat") or {}).get("playerMicroformatRenderer", {})
    if detail.get("videoId") != item.item_id:
        playability = (data.get("playabilityStatus") or {}).get("status")
        block = BlockClass.LOGIN_WALL if playability == "LOGIN_REQUIRED" else BlockClass.EXTRACTOR_ROT
        raise FetchError("YouTube page exposed no matching video details", block_class=block)
    caption, title = string(detail.get("shortDescription")), detail.get("title")
    streaming = data.get("streamingData") or {}
    formats = [fmt for key in ("formats", "adaptiveFormats") for fmt in streaming.get(key, [])
               if fmt.get("url")]
    audio = next((fmt for fmt in formats if fmt.get("mimeType", "").startswith("audio/")), None)
    combined = next(iter(streaming.get("formats") or []), {})
    video = next((fmt for fmt in formats if fmt.get("mimeType", "").startswith("video/")), {})
    return Result(normalized(
        **detected_identity(item, final), title=title, caption=caption,
        published_at=first(micro.get("publishDate"), micro.get("uploadDate")),
        views=first(detail.get("viewCount"), micro.get("viewCount")), duration_seconds=detail.get("lengthSeconds"),
        hashtags=hashtags(caption, hashtags(string(title)) or None), creator_handle=handle_from_url(micro.get("ownerProfileUrl")),
    ), media((audio or combined).get("url")), media(video.get("url")))


def handle_from_url(url):
    if isinstance(url, str):
        path = urlsplit(url).path.strip("/")
        if path.startswith("@"):
            return path.split("/")[0]
    return None


def reddit_page(item, body, final):
    tree = html_tree(body)
    target = f"t3_{item.item_id}" if item.item_id else None
    posts = tree.xpath("//shreddit-post")
    post = next((post for post in posts if not target or post.get("id") == target), None)
    if post is None:
        block = BlockClass.LOGIN_WALL if login_url(final) else BlockClass.EXTRACTOR_ROT
        if b"prove your humanity" in body.lower():
            block = BlockClass.JS_CHALLENGE
        raise FetchError("Reddit page exposed no matching post metadata", block_class=block)
    comments = []
    for node in tree.xpath("//shreddit-comment[@depth='0']"):
        if node.get("post-id") != post.get("id"):
            continue
        content = node.xpath(".//*[@slot='comment'] | .//*[@slot='comment-body']")
        if content:
            value = content[0].text_content().strip()
            if value and value not in {"[deleted]", "[removed]"}:
                comments.append(comment(value, id=(node.get("thingid") or "").removeprefix("t1_") or None,
                                        author=node.get("author"), published_at=timestamp(node.get("created-timestamp"))))
    texts = post.xpath(".//*[@slot='text-body']")
    caption = texts[0].text_content().strip() if texts else None
    score = post.get("score")
    return Result(normalized(
        **detected_identity(item, final, (post.get("id") or "").removeprefix("t3_") or None),
        title=post.get("post-title"), caption=caption, hashtags=hashtags(caption),
        published_at=post.get("created-timestamp"), creator_handle=None if post.get("author") == "[deleted]" else post.get("author"),
        comments_count=post.get("comment-count"), subreddit=post.get("subreddit-prefixed-name", "").removeprefix("r/") or None,
        reddit_score=int(score) if score and re.fullmatch(r"-?\d+", score) else None,
        reddit_comments=comments or None,
    ))


def public_page(item, settings, network, *, browser=False):
    parsers = {"youtube": youtube_page, "tiktok": tiktok_page, "reddit": reddit_page, "instagram": instagram_page}
    body, final, _ = page_data(network, settings, item.url, service=item.platform, browser=browser,
                               endpoint=settings["browser"]["cdp_endpoint"] if browser else "")
    return parsers[item.platform](item, body, final)


def replace_urls(value, url):
    if isinstance(value, str):
        return value.replace("{url}", url)
    if isinstance(value, list):
        return [replace_urls(child, url) for child in value]
    if isinstance(value, dict):
        return {key: replace_urls(child, url) for key, child in value.items()}
    return value


def apify(item, settings, network):
    actor = settings.get("apify", {}).get(item.platform, {})
    if not actor.get("actor"):
        raise FetchError("No Apify actor is configured for this platform")
    name = quote(actor["actor"].replace("/", "~"), safe="~")
    base = f"https://api.apify.com/v2/acts/{name}"
    headers = {"Authorization": f"Bearer {apify_token()}"}
    if network.apify_remaining <= 0 or not apify_token():
        raise FetchError("Apify requires a token and a positive per-run spend cap")
    metadata, _ = network.json(base, "apify", headers=headers)
    prices = metadata["data"].get("pricingInfos", [])
    now = timestamp(now=True)
    current = max((price for price in prices if price.get("startedAt") and price["startedAt"] <= now),
                  key=lambda price: price["startedAt"], default={})
    if (current.get("pricingModel") != "PAY_PER_EVENT" or current.get("isPPEPlatformUsagePaidByUser")
            or metadata["data"].get("actorType") == "SERVER"):
        raise FetchError("Apify actor pricing does not support the configured spend cap")
    charge = network.reserve_apify(actor.get("max_charge_usd"), item)
    query = urlencode({"limit": 10, "maxTotalChargeUsd": charge, "restartOnError": "false"})
    rows, _ = network.json(f"{base}/run-sync-get-dataset-items?{query}", "apify", headers=headers,
                           payload=replace_urls(actor["input"], item.url), timeout=240)
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("error") or row.get("errorDescription"):
            continue
        url = first(row.get("webVideoUrl"), row.get("url"), row.get("postUrl"), row.get("permalink"))
        if isinstance(url, str) and url.startswith("/r/"):
            url = "https://www.reddit.com" + url
        identity = detected_identity(item, url)
        raw_id = str(first(row.get("shortCode"), row.get("id"), ""))
        if item.platform == "reddit":
            raw_id = raw_id.removeprefix("t3_")
        try:
            identified = identify(url) if url else None
            matched_url = (isinstance(identified, Item) and identified.platform == item.platform
                           and identified.item_id and identified.item_id == identity.get("item_id"))
        except ValueError:
            matched_url = False
        if not matched_url and not (item.item_id and raw_id == item.item_id):
            continue
        author, video = row.get("authorMeta") or {}, row.get("videoMeta") or {}
        desc = string(first(row.get("text"), row.get("caption"), row.get("description"), row.get("body")))
        score = row.get("score")
        posted = first(row.get("createTimeISO"), row.get("timestamp"), row.get("date"), row.get("createdAt"))
        return Result(normalized(
            **identity, title=row.get("title"), caption=desc, hashtags=hashtags(desc),
            published_at=posted, views=first(row.get("playCount"), row.get("viewCount"), row.get("videoPlayCount")),
            likes=first(row.get("diggCount"), row.get("likesCount"), row.get("likes")) if item.platform != "reddit" else None,
            comments_count=first(row.get("commentCount"), row.get("commentsCount"), row.get("numberOfComments")),
            shares=first(row.get("shareCount"), row.get("sharesCount")), saves=first(row.get("collectCount"), row.get("saveCount")),
            duration_seconds=first(video.get("duration"), row.get("videoDuration"), row.get("duration")),
            sound_name=(row.get("musicMeta") or {}).get("musicName"),
            creator_handle=first(author.get("name"), row.get("ownerUsername"), handle_from_url(row.get("channelUrl")),
                                 row.get("username"), row.get("author")),
            creator_followers=first(author.get("fans"), row.get("numberOfSubscribers")),
            subreddit=string(row.get("communityName")) if item.platform == "reddit" else None,
            reddit_score=score if item.platform == "reddit" and type(score) is int else None,
        ), media(row.get("videoUrl")), media(row.get("videoUrl")))
    raise FetchError("Apify returned no matching data row")


def reddit_oembed(item, settings, network):
    query = urlencode({"url": item.url})
    raw, _ = network.json(f"https://www.reddit.com/oembed?{query}", "reddit")
    if str(raw.get("provider_name", "")).casefold() != "reddit" or not raw.get("title") or not raw.get("html"):
        raise FetchError("Reddit oEmbed returned no post metadata")
    tree = html_tree(raw["html"].encode())
    urls = tree.xpath("//blockquote/a[1]/@href")
    identity = detected_identity(item, urls[0] if urls else None)
    if not identity.get("canonical_url"):
        raise FetchError("Reddit oEmbed did not confirm the target permalink")
    sub = re.match(r"/r/([\w]+)/", urlsplit(identity["canonical_url"]).path)
    return Result(normalized(**identity, title=raw["title"], creator_handle=raw.get("author_name"),
                             subreddit=sub[1] if sub else None))


def video_oembed(item, settings, network):
    hosts = {"youtube": "www.youtube.com", "tiktok": "www.tiktok.com"}
    host = hosts[item.platform]
    query = urlencode({"url": item.url, "format": "json"} if item.platform == "youtube" else {"url": item.url})
    raw, _ = network.json(f"https://{host}/oembed?{query}", item.platform)
    if str(raw.get("provider_name", "")).casefold() != item.platform:
        raise FetchError("oEmbed returned an unexpected provider", block_class=BlockClass.EXTRACTOR_ROT)
    thumbnail = media(raw.get("thumbnail_url"))
    return Result(normalized(title=raw.get("title"), creator_handle=first(
        handle_from_url(raw.get("author_url")), raw.get("author_name")),
        thumbnail_url=thumbnail.url if thumbnail else None))


def instagram_page(item, body, final):
    tree = html_tree(body)
    urls = tree.xpath("//link[@rel='canonical']/@href | //meta[@property='og:url']/@content")
    identity = detected_identity(item, next(iter(urls), final))
    videos = tree.xpath("//meta[@property='og:video' or @property='og:video:secure_url']/@content")
    if not videos or not identity.get("canonical_url"):
        block = BlockClass.LOGIN_WALL if login_url(final) else BlockClass.EXTRACTOR_ROT
        raise FetchError("Instagram page exposed no matching video payload", block_class=block)
    titles = tree.xpath("//meta[@property='og:title']/@content")
    stream = media(videos[0])
    # og:description may contain an engagement summary. It is separate from the caption.
    return Result(normalized(**identity, title=next(iter(titles), None)), stream, stream)
