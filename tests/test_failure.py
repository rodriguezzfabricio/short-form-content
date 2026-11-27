from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from curl_cffi.requests.exceptions import Timeout

from shortform.core import config, identify
from shortform.ledger import connect, latest, upsert
from shortform.network import BlockClass, FetchError, Network, http_class, transport_class
from shortform.pages import page_data
from shortform.pipeline import Rung, harvest
from shortform.sources import extractor_class


class FailureTest(unittest.TestCase):
    def test_class_fixtures(self):
        fixtures = {
            BlockClass.RATE_LIMITED: lambda: http_class(429),
            BlockClass.TLS_BLOCK: lambda: transport_class(ConnectionResetError()),
            BlockClass.JS_CHALLENGE: lambda: http_class(403, body=b'<form id="challenge-form">'),
            BlockClass.LOGIN_WALL: lambda: http_class(403, authenticated=True),
            BlockClass.GEO_BLOCK: lambda: http_class(403, body=b'Not available in your country'),
            BlockClass.DEAD_CONTENT: lambda: http_class(404),
            BlockClass.EXTRACTOR_ROT: lambda: extractor_class('Account authentication is required', source='yt-dlp'),
            BlockClass.TRANSIENT: lambda: transport_class(Timeout("fixture deadline")),
        }
        self.assertEqual(set(fixtures), set(BlockClass))
        for block, classify in fixtures.items():
            with self.subTest(block=block):
                self.assertEqual(classify(), block)
        self.assertEqual(http_class(401), BlockClass.DEAD_CONTENT)
        self.assertEqual(http_class(410), BlockClass.DEAD_CONTENT)
        self.assertEqual(http_class(503), BlockClass.TRANSIENT)
        self.assertEqual(http_class(200, 'https://example.com/login?next=123', redirected=True), BlockClass.LOGIN_WALL)

    def test_browser_403_retries(self):
        settings = config()
        network = Network(settings)
        with patch.object(network, 'pace'), patch.object(network, 'backoff'), patch(
            'shortform.pages.browser_fetch', side_effect=[FetchError('HTTP 403', code=403), (b'ok', '', 'text/html')]
        ) as fetch:
            self.assertEqual(page_data(network, settings, 'https://example.com', browser=True)[0], b'ok')
        self.assertEqual(fetch.call_count, 2)

    def test_v2_migration_and_403_ledger_class(self):
        settings = config()
        item = identify('https://www.reddit.com/r/videos/comments/6rrwyj/')
        args = SimpleNamespace(browser=False, transcribe=False, features=False, keep_video=False)
        block = http_class(403, item.url + '.json')
        with patch('shortform.pipeline.local_sources', return_value=[Rung('reddit-json', raise_fetch(block))]), patch(
            'shortform.pipeline.apify_token', return_value=''
        ):
            record, = harvest([item], settings, Network(settings), args)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.sqlite3'
            with connect(path, writable=True) as conn:
                conn.execute('DROP TABLE queue')
                conn.execute('DROP TABLE apify_calls')
                for column in ('block_class', 'lane', 'attempt', 'proxy_id', 'retrieved_on', 'digest'):
                    conn.execute(f'ALTER TABLE observations DROP COLUMN {column}')
                conn.execute('PRAGMA user_version=2')
                conn.commit()
            with connect(path, writable=True) as conn:
                self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], 4)
                upsert(conn, record)
                row, = latest(conn)
        self.assertEqual(row['block_class'], 'login_wall')
        self.assertEqual(row['issues'][0]['block_class'], 'login_wall')
        self.assertEqual((row['lane'], row['attempt']), ('reddit-json', 1))


def raise_fetch(block):
    def fail(*args):
        raise FetchError('HTTP 403', code=403, block_class=block)
    return fail
