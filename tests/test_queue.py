from pathlib import Path
import tempfile
import time
import unittest

from shortform.core import identify
from shortform.ledger import connect, latest, upsert
from shortform.network import BlockClass, PlatformParked
from shortform.pipeline import build_record
from shortform.queue import claim, claim_apify, defer, drain_lock, enqueue, recover_inflight


class QueueTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / 'fixture.sqlite3'
        self.first = identify('https://www.youtube.com/shorts/IW8j1nNe5xk')
        self.second = identify('https://www.reddit.com/r/videos/comments/6rrwyj/')

    def test_enqueue_recover_defer_and_skip_terminal(self):
        with drain_lock(self.path), connect(self.path, writable=True) as conn:
            enqueue(conn, [self.first, self.second, self.first])
            self.assertCountEqual(claim(conn, 10), [self.first, self.second])
            self.assertEqual(claim(conn, 10), [])
        with drain_lock(self.path), connect(self.path, writable=True) as conn:
            self.assertRaises(RuntimeError, self.lock_again)
            recover_inflight(conn)
            self.assertCountEqual(claim(conn, 10), [self.first, self.second])
            defer(conn, [self.first], PlatformParked('youtube', time.monotonic() + 240, BlockClass.RATE_LIMITED))
            archive = build_record(self.second)
            archive.update(item_key=self.second.key, status='ok', lane='pullpush', digest='sample-hash',
                           retrieved_on=archive['sampled_at'])
            upsert(conn, archive, queue_key=self.second.key)
            row, = latest(conn)
            self.assertEqual((row['lane'], row['digest'], row['retrieved_on']),
                             ('pullpush', 'sample-hash', archive['sampled_at']))
            enqueue(conn, [self.first, self.second])
            self.assertEqual(claim(conn, 10), [])
            states = {row['platform']: (row['state'], row['last_block_class']) for row in conn.execute('SELECT * FROM queue')}
            self.assertEqual(states, {'reddit': ('done', None), 'youtube': ('pending', 'rate_limited')})
            conn.execute('UPDATE queue SET available_at = 0')
            item, = claim(conn, 1)
            failed = build_record(item)
            failed.update(item_key=item.key, status='unavailable', block_class='login_wall')
            upsert(conn, failed, queue_key=item.key)
            enqueue(conn, [item])
            self.assertEqual(claim(conn, 10), [])
            self.assertEqual(conn.execute("SELECT state FROM queue WHERE platform = 'youtube'").fetchone()[0], 'blocked')

    def lock_again(self):
        with drain_lock(self.path):
            self.fail('Second drainer acquired lock')

    def test_apify_guard_is_shared_across_connections_and_url_aliases(self):
        alias = identify('https://youtu.be/IW8j1nNe5xk')
        self.assertTrue(claim_apify(self.path, self.first))
        self.assertFalse(claim_apify(self.path, alias))
        self.assertTrue(claim_apify(self.path, self.second))
