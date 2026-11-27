from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import format_datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shortform.core import config, identify
from shortform.network import BlockClass, Network, PlatformParked
from shortform.pipeline import Rung, schedule_group
from shortform.sources import Result


class GovernorTest(unittest.TestCase):
    def setUp(self):
        self.network = Network(config())

    def test_short_retry_after_sleeps(self):
        now = [100.0]
        with patch('shortform.network.time.monotonic', side_effect=lambda: now[0]), patch(
            'shortform.network.time.time', return_value=100.0
        ), patch('shortform.network.time.sleep', side_effect=lambda delay: now.__setitem__(0, now[0] + delay)) as sleep:
            retry_after = format_datetime(datetime.fromtimestamp(107, timezone.utc), usegmt=True)
            self.network.backoff('youtube', 0, retry_after)
            self.network.pace('youtube')
        sleep.assert_called_once_with(7.0)
        self.assertGreaterEqual(self.network.buckets['youtube', 'youtube', None].ready, 109.0)

    def test_240_second_window_keeps_items_pending_and_drains_other_platform(self):
        args = SimpleNamespace(browser=False, transcribe=False, features=False, keep_video=False)
        tiktok = identify('https://www.tiktok.com/@hankgreen1/video/7047596209028074758')
        youtube = identify('https://www.youtube.com/shorts/IW8j1nNe5xk')
        calls = []

        def extract(item, settings, network):
            calls.append(item.platform)
            if item.platform == 'tiktok':
                network.backoff('tiktok', 0, '240', block_class=BlockClass.RATE_LIMITED)
            return Result({'title': 'Fixture'})

        with patch('shortform.pipeline.local_sources', return_value=[Rung('fixture', extract)]), ThreadPoolExecutor(
            max_workers=self.network.concurrency
        ) as executor:
            groups = list(schedule_group([tiktok, youtube, tiktok], self.network.settings, self.network, args, executor))
        self.assertCountEqual(calls, ['tiktok', 'youtube'])
        records = [row for rows, _, _ in groups for row in rows]
        self.assertEqual([(row['platform'], row['status']) for row in records], [('youtube', 'ok')])
        parked = next(remaining for _, remaining, park in groups if isinstance(park, PlatformParked))
        self.assertEqual(parked, [tiktok, tiktok])

    def test_success_rate_slows_the_same_lane(self):
        key = ('youtube', 'yt-dlp', None)
        with self.network.rung('youtube', 'yt-dlp'):
            for _ in range(3):
                self.network.outcome('youtube', False)
            self.assertLess(self.network.buckets[key].success_rate, 0.6)
            self.network.pace('youtube')
        self.assertGreater(self.network.buckets[key].ready - self.network.service_ready['youtube'], 1.5)
