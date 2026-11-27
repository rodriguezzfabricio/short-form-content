"""Run inside Instaloader's pipx environment and emit metadata only."""
import argparse
from datetime import timezone
import http.cookiejar
from itertools import islice
import json
import sys

import instaloader


def optional(getter):
    try:
        return getter()
    except (AttributeError, IndexError, KeyError, TypeError, instaloader.exceptions.InstaloaderException):
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("shortcode")
    parser.add_argument("--username")
    parser.add_argument("--session")
    parser.add_argument("--cookies")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()
    loader = instaloader.Instaloader(quiet=True, max_connection_attempts=1, request_timeout=15)
    if args.session:
        loader.load_session_from_file(args.username, args.session)
    elif args.cookies:
        jar = http.cookiejar.MozillaCookieJar(args.cookies)
        jar.load(ignore_discard=True, ignore_expires=False)
        cookies = {cookie.name: cookie.value for cookie in jar
                   if cookie.domain.lstrip(".") in {"instagram.com", "www.instagram.com"}}
        if cookies.get("sessionid"):
            loader.context.load_session(args.username or "", cookies)
    if args.profile:
        if not loader.context.is_logged_in:
            raise ValueError("Instagram profile expansion requires an Instagram session")
        profile = instaloader.Profile.from_username(loader.context, args.shortcode)
        print(json.dumps({"urls": [f"https://www.instagram.com/p/{post.shortcode}/"
                                   for post in islice(profile.get_posts(), args.limit)]}))
        return
    post = instaloader.Post.from_shortcode(loader.context, args.shortcode)
    if post.shortcode != args.shortcode:
        raise ValueError("Instagram resolved to a different shortcode")
    caption = optional(lambda: post.caption)
    clip = optional(lambda: post._field("clips_metadata")) or {}
    music = clip.get("music_info") or {}
    asset = music.get("music_asset_info") or {}
    original = clip.get("original_sound_info") or {}
    views = optional(lambda: post.video_play_count)
    fields = {
        "item_id": post.shortcode,
        "published_at": optional(lambda: post.date_utc.replace(tzinfo=timezone.utc).isoformat()),
        "title": optional(lambda: post.title),
        "caption": caption,
        "hashtags": optional(lambda: post.caption_hashtags) if caption is not None else None,
        "creator_handle": optional(lambda: post.owner_username),
        "creator_followers": optional(lambda: post.owner_profile.followers),
        "likes": optional(lambda: post.likes),
        "comments_count": optional(lambda: post.comments),
        "views": views if views is not None else optional(lambda: post.video_view_count),
        "duration_seconds": optional(lambda: post.video_duration),
        "sound_name": asset.get("title") or original.get("original_audio_title"),
    }
    print(json.dumps({"fields": fields, "video_url": optional(lambda: post.video_url)}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, instaloader.exceptions.InstaloaderException) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
