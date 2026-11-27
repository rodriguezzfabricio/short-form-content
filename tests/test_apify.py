from decimal import Decimal
from functools import partial
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from shortform.core import config, identify
from shortform.network import FetchError, Network
from shortform.queue import claim_apify
from shortform.sources import apify


class ApifyTest(unittest.TestCase):
    def test_one_capped_post_with_240_second_deadline_after_timeout(self):
        settings = config()
        settings['apify']['youtube']['max_charge_usd'] = '0.25'
        network = Network(settings)
        network.apify_remaining = Decimal('1')
        item = identify('https://www.youtube.com/shorts/IW8j1nNe5xk')
        alias = identify('https://youtu.be/IW8j1nNe5xk')
        pricing = {'data': {'pricingInfos': [{'pricingModel': 'PAY_PER_EVENT', 'isPPEPlatformUsagePaidByUser': False,
                                              'startedAt': '2026-01-01T00:00:00Z'}]}}

        def fixture(url, service, **kwargs):
            if 'payload' in kwargs:
                raise FetchError('Start response timed out')
            return pricing, url

        with tempfile.TemporaryDirectory() as directory, patch('shortform.sources.apify_token', return_value='fixture'), patch.object(
            network, 'json', side_effect=fixture
        ) as request:
            network.apify_claim = partial(claim_apify, Path(directory) / 'fixture.sqlite3')
            with self.assertRaisesRegex(FetchError, 'Start response timed out'):
                apify(item, settings, network)
            with self.assertRaisesRegex(FetchError, 'already attempted'):
                apify(alias, settings, network)
        posts = [call for call in request.call_args_list if 'payload' in call.kwargs]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].kwargs['timeout'], 240)
        self.assertEqual(parse_qs(urlsplit(posts[0].args[0]).query)['maxTotalChargeUsd'], ['0.25'])
        self.assertEqual(network.apify_remaining, Decimal('0.75'))
