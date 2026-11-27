"""Expand bounded platform collections into individual harvest items."""
import re
from urllib.parse import urljoin

from .core import Item, identify
from .network import BlockClass, FetchError
from .pages import html_tree, page_data
from .sources import subprocess_json, yt_args
from .youtube_api import YouTubeAPI


def flat_entries(target, settings, network, limit):
    platform = target.platform
    cookie = bool(settings['auth']['cookie_jars'].get(platform))
    command = yt_args(settings, platform, cookies=cookie, retries=0, playlist=True)
    return subprocess_json(command + ['--flat-playlist', '--playlist-end', str(limit), '--dump-single-json',
                                      '--skip-download', '--', target.url],
                           settings, network, platform, source='yt-dlp').get('entries') or []


def youtube_urls(target, settings, network, limit):
    api = YouTubeAPI(settings, network)
    value = target.identifier
    if api.key and (target.kind == 'playlist' or value.startswith(('@', 'UC'))):
        yield from (api.playlist(value, limit) if target.kind == 'playlist' else api.uploads(value, limit))
        return
    if target.kind == 'uploads':
        if not re.fullmatch(r'UC[\w-]{22}', value, re.ASCII):
            body, _, _ = page_data(network, settings, target.url, service='youtube')
            match = re.search(rb'"externalId"\s*:\s*"(UC[\w-]{22})"', body)
            if match is None:
                tree = html_tree(body)
                ids = tree.xpath('//meta[@itemprop="channelId"]/@content')
                ids.extend(url.rsplit('/', 1)[-1] for url in tree.xpath('//link[@rel="canonical"]/@href')
                           if '/channel/' in url)
                value = next((item for item in ids if re.fullmatch(r'UC[\w-]{22}', item, re.ASCII)), '')
            else:
                value = match[1].decode()
            if not value:
                raise FetchError('YouTube channel did not expose its uploads playlist',
                                 block_class=BlockClass.EXTRACTOR_ROT)
        target = identify(f'https://www.youtube.com/playlist?list=UU{value[2:]}')
    for entry in flat_entries(target, settings, network, limit):
        if entry and isinstance(entry.get('id'), str):
            yield f"https://www.youtube.com/watch?v={entry['id']}"


def instagram_urls(target, settings, network, limit, browser):
    auth = settings['auth']
    credentials = []
    if auth['instagram_username'] and auth['instagram_session']:
        credentials = ['--username', auth['instagram_username'], '--session', auth['instagram_session']]
    elif jar := auth['cookie_jars'].get('instagram'):
        credentials = ['--cookies', jar]
    if credentials:
        argv = [settings['bin']['instaloader_python'], '-m', 'shortform.instagram', target.identifier,
                '--profile', '--limit', str(limit), *credentials]
        raw = subprocess_json(argv, settings, network, 'instagram', source='Instaloader')
        yield from raw.get('urls', [])
        return
    if not (browser or settings['browser']['cdp_endpoint'] or settings['browser']['profile_dir']):
        raise FetchError('Instagram profile expansion requires a configured session or browser profile',
                         block_class=BlockClass.LOGIN_WALL)
    body, final, _ = page_data(network, settings, target.url, service='instagram', browser=True,
                               endpoint=settings['browser']['cdp_endpoint'])
    for href in html_tree(body).xpath('//a/@href'):
        if re.match(r'^/(?:[\w.]+/)?(?:p|reel)/[\w-]+/', href, re.ASCII):
            yield urljoin(final, href)


def expand(target, settings, network, limit, *, browser=False):
    seen = set()
    with network.rung(target.platform, f'{target.platform}-{target.kind}'):
        network.manifest.attempt(f'{target.platform}-{target.kind}')
        if target.platform == 'youtube':
            urls = youtube_urls(target, settings, network, limit)
        elif target.platform == 'instagram':
            urls = instagram_urls(target, settings, network, limit, browser)
        else:
            urls = (next((url for url in (entry.get('webpage_url'), entry.get('url'))
                          if isinstance(url, str) and url.startswith(('http://', 'https://'))),
                         f'https://www.tiktok.com/@{target.identifier}/video/{entry.get("id")}')
                    for entry in flat_entries(target, settings, network, limit) if entry)
        for url in urls:
            if not isinstance(url, str):
                continue
            try:
                item = identify(url)
            except ValueError:
                continue
            if not isinstance(item, Item) or item.platform != target.platform or not item.item_id or item.key in seen:
                continue
            seen.add(item.key)
            yield item
            if len(seen) >= limit:
                return
    if not seen:
        raise FetchError(f'{target.platform} collection exposed no items', block_class=BlockClass.EXTRACTOR_ROT)
