import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from shortform.core import config, identify
from shortform.network import BlockClass, http_class
from shortform.reddit_auth import reddit_token
from shortform.sources import pullpush


class RedditTest(unittest.TestCase):
    def test_pullpush_normalizes_archive(self):
        item = identify('https://www.reddit.com/r/videos/comments/6rrwyj/')
        network = Mock()
        network.json.return_value = ({'data': [{'id': item.item_id, 'score': -2, 'num_comments': 51,
                                                'title': 'Archive fixture', 'created_utc': 1503000000}]}, '')
        result = pullpush(item, config(), network)
        self.assertEqual(result.fields['reddit_score'], -2)
        self.assertEqual(result.fields['comments_count'], 51)
        self.assertTrue(result.fields['retrieved_on'].endswith('Z'))
        self.assertEqual(network.json.call_args.args[1], 'pullpush')
        self.assertEqual(http_class(403, body=b'does not provide free scraping resources for agents'),
                         BlockClass.RATE_LIMITED)

    def test_oauth_acquire_refresh_and_static_fallback(self):
        settings = config()
        network = Mock()
        network.json.side_effect = [({'access_token': 'first', 'expires_in': 3600}, ''),
                                    ({'access_token': 'second', 'expires_in': 3600}, ''), OSError('transport')]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'reddit.session'
            settings['auth'].update(reddit_client_id='client', reddit_client_secret='secret',
                                    reddit_session=str(path), reddit_access_token='fallback')
            with patch('shortform.reddit_auth.time.time', return_value=1000):
                self.assertEqual(reddit_token(settings, network), 'first')
                self.assertEqual(reddit_token(settings, network), 'first')
            self.assertEqual(network.json.call_args.kwargs['form']['grant_type'], 'client_credentials')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            state = json.loads(path.read_text())
            self.assertEqual(state['expires_at'], 4600)
            settings['auth']['reddit_refresh_token'] = 'refresh'
            with patch('shortform.reddit_auth.time.time', return_value=4541):
                self.assertEqual(reddit_token(settings, network), 'second')
            self.assertEqual(network.json.call_args.kwargs['form'],
                             {'grant_type': 'refresh_token', 'refresh_token': 'refresh'})
            with patch('shortform.reddit_auth.time.time', return_value=8200):
                self.assertEqual(reddit_token(settings, network), 'fallback')

    def test_installed_grant_reuses_device(self):
        settings = config()
        network = Mock()
        network.json.return_value = ({'access_token': 'first', 'expires_in': 3600}, '')
        with tempfile.TemporaryDirectory() as directory:
            settings['auth'].update(reddit_client_id='client', reddit_grant='installed_client',
                                    reddit_session=str(Path(directory) / 'reddit.session'))
            with patch('shortform.reddit_auth.time.time', return_value=1000):
                reddit_token(settings, network)
            first = network.json.call_args.kwargs['form']
            with patch('shortform.reddit_auth.time.time', return_value=5000):
                reddit_token(settings, network)
            self.assertTrue(first['grant_type'].endswith('installed_client'))
            self.assertEqual(network.json.call_args.kwargs['form'], first)
