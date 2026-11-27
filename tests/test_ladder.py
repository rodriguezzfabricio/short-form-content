from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shortform.core import config, identify
from shortform.network import BlockClass, FetchError, Network
from shortform.pipeline import Rung, harvest, local_sources
from shortform.sources import Result


class LadderTest(unittest.TestCase):
    def setUp(self):
        self.settings = config()
        self.network = Network(self.settings)
        self.item = identify('https://www.youtube.com/shorts/IW8j1nNe5xk')
        self.args = SimpleNamespace(browser=False, transcribe=False, features=False, keep_video=False)

    def test_breadcrumb_does_not_win_and_breaker_is_run_wide(self):
        calls = []

        def fail(*args):
            calls.append(self.network.attempts())
            raise FetchError('Temporary failure', block_class=BlockClass.TRANSIENT)

        def breadcrumb(*args):
            return Result({'title': 'Fixture title', 'thumbnail_url': 'https://example.test/thumbnail'})

        rungs = [Rung('yt-dlp', fail, 5), Rung('youtube-oembed', breadcrumb, 1, breadcrumb=True)]
        with patch('shortform.pipeline.local_sources', return_value=rungs):
            first, second = harvest([self.item, self.item], self.settings, self.network, self.args)
        self.assertEqual(calls, [1, 1])
        self.assertEqual(first['status'], 'failed')
        self.assertEqual(first['title'], 'Fixture title')
        self.assertEqual(first['thumbnail_url'], 'https://example.test/thumbnail')
        self.assertEqual(second['extractor_path'], ['youtube-oembed'])
        self.assertEqual(second['issues'][0]['block_class'], 'transient')

    def test_budgets_and_browser_escalation(self):
        self.settings['net']['attempt_budgets']['yt-dlp'] = 1

        def fail(*args):
            raise FetchError('HTTP 403', code=403, block_class=BlockClass.LOGIN_WALL)

        rungs = [Rung('yt-dlp', fail), Rung('playwright-youtube', lambda *args: Result({'title': 'Full'}))]
        with patch('shortform.pipeline.local_sources', return_value=rungs):
            record, = harvest([self.item], self.settings, self.network, self.args)
        self.assertEqual((record['status'], record['lane'], record['attempt']), ('ok', 'playwright-youtube', 2))
        self.assertEqual(record['issues'][0]['block_class'], BlockClass.LOGIN_WALL)

    def test_anonymous_instagram_does_not_start_instaloader(self):
        item = identify('https://www.instagram.com/reel/Chunk8-jurw/')
        self.assertNotIn('instaloader', [r.name for r in local_sources(item, self.settings, False)])
        self.settings['auth'].update(instagram_username='fixture', instagram_session='fixture.session')
        self.assertIn('instaloader', [r.name for r in local_sources(item, self.settings, False)])
