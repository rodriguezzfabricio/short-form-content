"""Optional YouTube Data API v3 batches and channel uploads."""
import re
from urllib.parse import urlencode

from .sources import handle_from_url, normalized
from .core import hashtags, string

BASE = "https://www.googleapis.com/youtube/v3"


def duration(value):
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value or "")
    if match and any(match.groups()):
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        return ((days * 24 + hours) * 60 + minutes) * 60 + seconds
    return None


class YouTubeAPI:
    def __init__(self, settings, network):
        self.key = settings["auth"]["youtube_api_key"]
        self.network = network

    def request(self, resource, **query):
        if not self.key:
            raise ValueError("Set auth.youtube_api_key in config.local.toml")
        url = f"{BASE}/{resource}?{urlencode(query)}"
        data, _ = self.network.json(url, "youtube_api", headers={"X-Goog-Api-Key": self.key})
        return data

    def pages(self, resource, ids, parts):
        ids = list(dict.fromkeys(filter(None, ids)))
        for start in range(0, len(ids), 50):
            yield from self.request(resource, part=parts, id=",".join(ids[start:start + 50])).get("items", [])

    def videos(self, ids):
        return {row["id"]: row for row in self.pages("videos", ids, "snippet,contentDetails,statistics")}

    def channels(self, ids):
        return {row["id"]: row for row in self.pages("channels", ids, "snippet,statistics")}

    def uploads(self, channel, limit):
        key = "forHandle" if channel.startswith("@") else "id"
        rows = self.request("channels", part="contentDetails", **{key: channel}).get("items", [])
        if not rows:
            return
        yield from self.playlist(rows[0]["contentDetails"]["relatedPlaylists"]["uploads"], limit)

    def playlist(self, playlist_id, limit):
        params = {}
        while limit > 0:
            data = self.request("playlistItems", part="contentDetails", playlistId=playlist_id,
                                maxResults=min(limit, 50), **params)
            for row in data.get("items", []):
                video_id = row.get("contentDetails", {}).get("videoId")
                if video_id:
                    yield f"https://www.youtube.com/watch?v={video_id}"
                    limit -= 1
                    if not limit:
                        return
            if not data.get("nextPageToken"):
                break
            params["pageToken"] = data["nextPageToken"]


def fields(video, channel):
    info, stats = video.get("snippet", {}), video.get("statistics", {})
    channel_info, channel_stats = channel.get("snippet", {}), channel.get("statistics", {})
    caption = string(info.get("description"))
    custom_url = channel_info.get("customUrl")
    return normalized(
        published_at=info.get("publishedAt"), title=info.get("title"), caption=caption,
        hashtags=hashtags(caption), views=stats.get("viewCount"), likes=stats.get("likeCount"),
        comments_count=stats.get("commentCount"), duration_seconds=duration(video.get("contentDetails", {}).get("duration")),
        creator_handle=handle_from_url(custom_url),
        creator_followers=None if channel_stats.get("hiddenSubscriberCount") else channel_stats.get("subscriberCount"),
    )
