from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shortform.__main__ import input_items
from shortform.collections import expand
from shortform.core import Collection, config, identify
from shortform.network import Network


class CollectionsTest(unittest.TestCase):
    def setUp(self):
        self.settings = config()
        self.network = Network(self.settings)

    def test_channel_resolves_to_uploads_playlist_and_caps(self):
        target = identify('https://www.youtube.com/@creator/shorts')
        self.assertIsInstance(target, Collection)
        self.assertEqual(target.kind, 'uploads')
        with patch('shortform.collections.page_data', return_value=(
            b'<link rel="canonical" href="https://www.youtube.com/channel/UCBJycsmduvYEL83R_U4JriQ">', '', 'text/html'
        )), patch('shortform.collections.flat_entries', return_value=[{'id': 'IW8j1nNe5xk'}, {'id': 'W0D8InBUi1E'}]) as flat:
            item, = expand(target, self.settings, self.network, 1)
        self.assertEqual(item.item_id, 'IW8j1nNe5xk')
        self.assertEqual(flat.call_args.args[0].identifier, 'UUBJycsmduvYEL83R_U4JriQ')

    def test_playlist_and_profile_item_normalization(self):
        cases = [
            ('https://www.youtube.com/playlist?list=PLfixture', {'id': 'IW8j1nNe5xk'}, 'IW8j1nNe5xk'),
            ('https://www.tiktok.com/@hankgreen1', {'id': '7047596209028074758', 'url': '7047596209028074758'},
             '7047596209028074758'),
        ]
        for url, entry, item_id in cases:
            with self.subTest(url=url), patch('shortform.collections.flat_entries', return_value=[entry, entry]):
                args = SimpleNamespace(url=url, batch=None, limit=1, browser=False)
                item, = input_items(args, self.settings, self.network)
                self.assertEqual(item.item_id, item_id)

    def test_instagram_browser_profile_links(self):
        target = identify('https://www.instagram.com/instagram/')
        body = b'<a href="/reel/Chunk8-jurw/">Reel</a><a href="/accounts/login/">Login</a>'
        with patch('shortform.collections.page_data', return_value=(body, target.url, 'text/html')):
            item, = expand(target, self.settings, self.network, 5, browser=True)
        self.assertEqual(item.item_id, 'Chunk8-jurw')
