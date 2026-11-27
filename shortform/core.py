"""Configuration, URL identity, and nullable field normalization."""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import math
import re
import stat
import sys
import time
import tomllib
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
IMPERSONATIONS = ("chrome", "safari", "firefox")
COOKIE_PLATFORMS = ("youtube", "tiktok", "instagram")


def config(path=None):
    with (ROOT / "config.toml").open("rb") as stream:
        settings = tomllib.load(stream)
    settings.setdefault("net", {}).setdefault("impersonate", list(IMPERSONATIONS))
    settings["net"].setdefault("attempt_budgets", {})
    settings["net"].setdefault("proxy_id", "")
    settings["net"].setdefault("concurrency", 4)
    settings["net"].setdefault("runs_dir", "runs")
    settings["browser"].setdefault("profile_dir", "")
    settings["auth"].setdefault("cookie_jars", {})
    settings["auth"].setdefault("cookie_max_age_days", 30)
    settings["media"].setdefault("audio_cache_hours", 24)
    settings["rate_seconds"].setdefault("pullpush", 4.5)
    for key, default in {"reddit_client_id": "", "reddit_client_secret": "", "reddit_refresh_token": "",
                         "reddit_grant": "client_credentials", "reddit_session": "reddit.session"}.items():
        settings["auth"].setdefault(key, default)
    override = Path(path or ROOT / "config.local.toml").expanduser().resolve()
    if path or override.is_file():
        with override.open("rb") as stream:
            merge(settings, tomllib.load(stream))
    profiles = settings["net"]["impersonate"]
    if not isinstance(profiles, list) or not profiles or any(p not in IMPERSONATIONS for p in profiles):
        raise ValueError("net.impersonate must list chrome, safari, or firefox")
    budgets = settings["net"]["attempt_budgets"]
    if not isinstance(budgets, dict) or any(type(value) is not int or value < 0 for value in budgets.values()):
        raise ValueError("net.attempt_budgets must contain nonnegative integers")
    cap = settings["net"]["concurrency"]
    if type(cap) is not int or not 4 <= cap <= 6:
        raise ValueError("net.concurrency must be between 4 and 6")
    ceiling = settings["net"].setdefault("retry_wait_ceiling_seconds", settings["retry"]["max_seconds"])
    if type(ceiling) not in {int, float} or not math.isfinite(ceiling) or ceiling < 0:
        raise ValueError("net.retry_wait_ceiling_seconds must be finite and nonnegative")
    cache_hours = settings["media"]["audio_cache_hours"]
    if type(cache_hours) not in {int, float} or not math.isfinite(cache_hours) or cache_hours <= 0:
        raise ValueError("media.audio_cache_hours must be finite and positive")
    if settings["browser"]["profile_dir"]:
        settings["browser"]["profile_dir"] = str(
            (override.parent / Path(settings["browser"]["profile_dir"]).expanduser()).resolve())
    for key, value in settings["bin"].items():
        settings["bin"][key] = str(Path(value).expanduser())
    for key in ("instagram_session", "reddit_session"):
        if settings["auth"][key]:
            settings["auth"][key] = str((override.parent / Path(settings["auth"][key]).expanduser()).resolve())
    settings["auth"]["cookie_jars"] = validated_cookie_jars(settings["auth"], override.parent)
    settings["database"] = ROOT / Path(settings["database"]).expanduser()
    settings["net"]["runs_dir"] = ROOT / Path(settings["net"]["runs_dir"]).expanduser()
    settings["media"]["retained_dir"] = ROOT / Path(settings["media"]["retained_dir"]).expanduser()
    return settings


def validated_cookie_jars(auth, directory):
    jars = auth["cookie_jars"]
    max_age = auth["cookie_max_age_days"]
    if not isinstance(jars, dict) or any(name not in COOKIE_PLATFORMS for name in jars):
        raise ValueError("auth.cookie_jars supports youtube, tiktok, and instagram")
    if type(max_age) is not int or max_age < 1:
        raise ValueError("auth.cookie_max_age_days must be a positive integer")
    if auth.get("cookie_jar"):
        print("sf: set auth.cookie_jars per platform to use cookies", file=sys.stderr)
    valid = {}
    for platform, value in jars.items():
        if not value:
            continue
        path = (directory / Path(value).expanduser()).resolve()
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise OSError("expected a regular file")
            path.chmod(0o600)
            if any(path.samefile(other) for other in valid.values()):
                raise ValueError("Each platform must use a separate cookie jar")
            with path.open("rb") as stream:
                if stream.readline(128).strip() not in {b"# Netscape HTTP Cookie File", b"# HTTP Cookie File"}:
                    raise OSError("expected a Netscape-format cookie file")
            if time.time() - info.st_mtime > max_age * 86400:
                print(f"sf: {platform} cookie jar is older than {max_age} days", file=sys.stderr)
            valid[platform] = str(path)
        except OSError as exc:
            print(f"sf: {platform} cookie jar unavailable ({exc.strerror or exc})", file=sys.stderr)
    return valid


def merge(target, overrides):
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            merge(target[key], value)
        else:
            target[key] = value


@dataclass(frozen=True)
class Item:
    platform: str
    item_id: str | None
    url: str
    source_url: str

    @property
    def key(self):
        return f"id:{self.item_id}" if self.item_id else f"url:{self.url}"


@dataclass(frozen=True)
class Collection:
    platform: str
    kind: str
    identifier: str
    url: str


def identify(url):
    url = url.strip()
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    path = unquote(parsed.path).rstrip("/")
    if parsed.scheme not in {"http", "https"} or parsed.username or not host:
        raise ValueError("Expected an HTTP(S) item URL")
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}:
        video = re.fullmatch(r"/(?:shorts/|live/|embed/)?([\w-]{11})", path, re.ASCII)
        value = (video[1] if video else None) if path != "/watch" else parse_qs(parsed.query).get("v", [""])[0]
        if value and re.fullmatch(r"[\w-]{11}", value, re.ASCII):
            canonical = f"https://www.youtube.com/{'shorts/' if path.startswith('/shorts/') else 'watch?v='}{value}"
            return Item("youtube", value, canonical, url)
        playlist = parse_qs(parsed.query).get("list", [""])[0]
        if path == "/playlist" and re.fullmatch(r"[\w-]+", playlist, re.ASCII):
            return Collection("youtube", "playlist", playlist, f"https://www.youtube.com/playlist?list={playlist}")
        channel = re.fullmatch(r"/(@[\w.-]+|channel/UC[\w-]+|(?:c|user)/[\w.-]+)(?:/(?:videos|shorts|streams))?",
                               path, re.ASCII)
        if channel:
            name = channel[1].removeprefix("channel/")
            return Collection("youtube", "uploads", name, f"https://www.youtube.com/{channel[1]}")
    elif host == "tiktok.com" or host.endswith(".tiktok.com") or host in {"tiktokv.com", "www.tiktokv.com"}:
        match = re.fullmatch(r"/(?:@([\w.-]*)|share)/(video|photo)/(\d+)", path)
        if match:
            handle = f"@{match[1]}" if match[1] else "share"
            return Item("tiktok", match[3], f"https://www.tiktok.com/{handle}/{match[2]}/{match[3]}", url)
        if (host in {"vm.tiktok.com", "vt.tiktok.com"} or path.startswith("/t/")) and path:
            return Item("tiktok", None, urlunsplit(("https", host, parsed.path, "", "")), url)
        if profile := re.fullmatch(r"/@([\w.-]+)", path, re.ASCII):
            return Collection("tiktok", "profile", profile[1], f"https://www.tiktok.com/@{profile[1]}")
    elif host in {"instagram.com", "www.instagram.com", "m.instagram.com"}:
        match = re.fullmatch(r"/(?:[\w.]+/)?(reels?|p|tv)/([\w-]+)(?:/embed)?", path, re.ASCII)
        if match:
            kind = "reel" if match[1].startswith("reel") else match[1]
            return Item("instagram", match[2], f"https://www.instagram.com/{kind}/{match[2]}/", url)
        if re.fullmatch(r"/share/(?:reel/|p/)?[\w-]+", path, re.ASCII):
            return Item("instagram", None, urlunsplit(("https", "www.instagram.com", parsed.path, "", "")), url)
        if profile := re.fullmatch(r"/([\w.]+)(?:/reels)?", path, re.ASCII):
            name = profile[1].lower()
            if name not in {"accounts", "about", "developer", "direct", "explore", "p", "reel", "reels", "stories", "tv"}:
                return Collection("instagram", "profile", name, f"https://www.instagram.com/{name}/")
    elif host == "reddit.com" or host.endswith(".reddit.com") or host == "redd.it":
        path = path.removesuffix(".json")
        match = re.search(r"(?:^|/)comments/([a-zA-Z0-9]+)(?:/([^/]+))?", path)
        if match:
            root = path[:match.start()].rstrip("/")
            slug = f"/{match[2]}" if match[2] else ""
            value = match[1].lower()
            return Item("reddit", value, f"https://www.reddit.com{root}/comments/{value}{slug}/", url)
        if host == "redd.it" and re.fullmatch(r"/[\da-z]+", path):
            return Item("reddit", path[1:], f"https://www.reddit.com/comments{path}/", url)
        if re.fullmatch(r"/r/[\w]+/s/[\w-]+", path):
            return Item("reddit", None, f"https://www.reddit.com{path}", url)
    raise ValueError("Expected a supported item, channel, playlist, or profile URL")


def timestamp(value=None, *, now=False):
    try:
        if now:
            dt = datetime.now(timezone.utc)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            dt = datetime.fromtimestamp(value, timezone.utc)
        elif isinstance(value, str) and "T" in value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return None
        else:
            return None
        return dt.astimezone(timezone.utc).isoformat(timespec="microseconds" if now else "auto").replace("+00:00", "Z")
    except (ValueError, OSError, OverflowError):
        return None


def number(value, *, integer=False):
    if isinstance(value, bool) or value is None:
        return None
    try:
        if integer and isinstance(value, (str, int)):
            result = int(value)
        else:
            result = float(value)
            if not math.isfinite(result) or (integer and not result.is_integer()):
                return None
            result = int(result) if integer else result
        return result if result >= 0 and (not integer or result <= 2**63 - 1) else None
    except (TypeError, ValueError, OverflowError):
        return None


def string(value):
    return value if isinstance(value, str) else None


def hashtags(caption, tags=None):
    if tags is None and caption is None:
        return None
    values = [tag.lstrip("#").casefold() for tag in (tags or []) if isinstance(tag, str)]
    values.extend(tag.casefold() for tag in re.findall(r"(?<![\w#])#(\w+)", caption or ""))
    return list(dict.fromkeys(tag for tag in values if tag))


COUNTS = ("views", "likes", "comments_count", "shares", "saves", "creator_followers")
TEXT = ("title", "caption", "sound_name", "creator_handle", "subreddit")
JSON_FIELDS = ("hashtags", "transcript_words", "scene_timestamps", "reddit_comments", "extractor_path", "issues")
