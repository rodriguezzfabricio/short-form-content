"""Durable batch state and a one-call guard for paid extraction."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import os
import time

from .core import Item, timestamp
from .ledger import connect


@contextmanager
def drain_lock(database):
    database.parent.mkdir(parents=True, exist_ok=True)
    path = database.with_name(f'{database.name}.queue.lock')
    with open(path, 'a', opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another harvest is draining this ledger queue') from None
        yield


def enqueue(conn, items):
    with conn:
        conn.executemany('INSERT OR IGNORE INTO queue (platform, item_key, canonical_url, source_url) VALUES (?,?,?,?)',
                         ((item.platform, item.key, item.url, item.source_url) for item in items))


def recover_inflight(conn):
    with conn:
        conn.execute("UPDATE queue SET state = 'pending' WHERE state = 'inflight'")


def claim(conn, limit):
    with conn:
        rows = list(conn.execute('''
            UPDATE queue SET state = 'inflight', attempts = attempts + 1 WHERE rowid IN (
                SELECT rowid FROM queue WHERE state = 'pending' AND available_at <= ? ORDER BY rowid LIMIT ?
            ) RETURNING *
        ''', (time.time(), limit)))
    return [Item(row['platform'], row['item_key'][3:] if row['item_key'].startswith('id:') else None,
                 row['canonical_url'], row['source_url']) for row in rows]


def defer(conn, items, parked):
    available_at = time.time() + max(0, parked.until - time.monotonic())
    with conn:
        conn.execute('''
            UPDATE queue SET available_at = max(available_at, ?), last_block_class = ?
            WHERE state = 'pending' AND platform = ?
        ''', (available_at, parked.block_class, parked.platform))
        conn.executemany('''
            UPDATE queue SET state = 'pending', available_at = max(available_at, ?), last_block_class = ?
            WHERE platform = ? AND item_key = ? AND state = 'inflight'
        ''', ((available_at, parked.block_class, item.platform, item.key) for item in items))


def pending_count(conn):
    return conn.execute("SELECT count(*) FROM queue WHERE state = 'pending'").fetchone()[0]


def claim_apify(database, item):
    digest = sha256(f'{item.platform}\0{item.key}'.encode()).hexdigest()
    with connect(database, writable=True) as conn, conn:
        return bool(conn.execute('INSERT OR IGNORE INTO apify_calls VALUES (?,?)',
                                 (digest, timestamp(now=True))).rowcount)
