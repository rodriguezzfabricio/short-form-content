import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tempfile
import threading
import unittest
from unittest.mock import patch

from shortform.core import config
from shortform.network import BlockClass, FetchError, Network, PlatformParked, requests
from shortform.sources import yt_args


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/redirect'):
            self.send_response(302)
            host = 'localhost' if self.path.endswith('cross-origin') else '127.0.0.1'
            self.send_header('Location', f'http://{host}:{self.server.server_port}/headers')
            self.end_headers()
            return
        code = int(self.path[1:]) if self.path[1:].isdecimal() else 200
        body = json.dumps({key.lower(): value for key, value in self.headers.items()}).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        if code == 429:
            self.send_header('Retry-After', '240')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=2)
        cls.server.server_close()

    def setUp(self):
        self.settings = config()
        self.settings['net'].update(impersonate=['safari'], seed=4)
        self.settings['rate_seconds']['fetch'] = 0
        self.network = Network(self.settings)

    def test_impersonation_and_ca(self):
        with patch('shortform.network.requests.request', wraps=requests.request) as request:
            body, final, content_type = self.network.get(self.base + '/headers', 'fetch')
        self.assertEqual(request.call_args.kwargs['impersonate'], 'safari')
        self.assertTrue(request.call_args.kwargs['verify'].endswith('cacert.pem'))
        self.assertEqual(content_type, 'application/json')
        self.assertEqual(final, self.base + '/headers')
        self.assertIn('Safari/', json.loads(body)['user-agent'])
        args = yt_args(self.settings, 'youtube')
        self.assertEqual(args[args.index('--impersonate') + 1], 'chrome')

    def test_cap_and_http_error_contract(self):
        with self.assertRaisesRegex(FetchError, 'Response exceeded the byte limit') as caught:
            self.network.get(self.base + '/headers', 'fetch', max_bytes=7)
        self.assertIsNone(caught.exception.code)
        self.assertFalse(caught.exception.unavailable)
        for code in (403, 404):
            with self.subTest(code=code), self.assertRaisesRegex(FetchError, f'HTTP {code}') as caught:
                self.network.get(f'{self.base}/{code}', 'fetch', max_bytes=7)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(caught.exception.unavailable, code == 404)
            self.assertEqual(caught.exception.block_class, BlockClass.DEAD_CONTENT if code == 404 else BlockClass.TRANSIENT)

    def test_redirects_strip_both_credential_headers(self):
        headers = {'Authorization': 'fixture-token', 'X-Goog-Api-Key': 'fixture-key'}
        direct, _ = self.network.json(self.base + '/headers', 'fetch', headers=headers)
        self.assertEqual(direct['authorization'], 'fixture-token')
        self.assertEqual(direct['x-goog-api-key'], 'fixture-key')
        for route in ('/redirect', '/redirect-cross-origin'):
            with self.subTest(route=route):
                redirected, final = self.network.json(self.base + route, 'fetch', headers=headers)
                self.assertTrue(final.endswith('/headers'))
                self.assertNotIn('authorization', redirected)
                self.assertNotIn('x-goog-api-key', redirected)

    def test_manifest_contains_counts_and_no_credentials(self):
        headers = {'Authorization': 'fixture-token'}
        body, _, _ = self.network.get(self.base + '/redirect', 'fetch', headers=headers)
        with tempfile.TemporaryDirectory() as directory:
            path = self.network.manifest.write(directory, 'fetch')
            data = json.loads(path.read_text())
            self.assertNotIn('fixture-token', path.read_text())
        self.assertEqual(data['attempts_by_lane'], {'fetch': 1})
        self.assertEqual(data['http_attempts_by_lane'], {'fetch': 2})
        self.assertEqual(data['http_statuses'], {'200': 1, '302': 1})
        self.assertEqual(data['http_classes'], {'2xx': 1, '3xx': 1})
        self.assertEqual(data['http_body_bytes'], len(body))
        self.assertGreaterEqual(data['http_latency_ms']['p95'], data['http_latency_ms']['p50'])

    def test_http_429_manifest_and_parking(self):
        with self.network.rung('tiktok', 'tiktok-page'), self.assertRaises(PlatformParked):
            self.network.get(self.base + '/429', 'tiktok')
        self.assertEqual(self.network.manifest.statuses, {'429': 1})
        self.assertEqual(self.network.manifest.rate_limit_waits, [240])
        self.assertEqual(self.network.manifest.rate_limit_parks, 1)
