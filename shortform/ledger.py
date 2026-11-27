"""SQLite ledger, append-only migrations, and analysis queries."""
from contextlib import contextmanager
import json
import sqlite3

from .core import COUNTS, JSON_FIELDS, TEXT

REQUIRED = {
    "platform": "TEXT NOT NULL CHECK (platform IN ('youtube','tiktok','instagram','reddit'))",
    "item_key": "TEXT NOT NULL",
    "canonical_url": "TEXT NOT NULL",
    "source_url": "TEXT NOT NULL",
    "sampled_at": "TEXT NOT NULL",
    "status": "TEXT NOT NULL CHECK (status IN ('ok','failed','unavailable'))",
    "extractor_path": "TEXT NOT NULL",
    "issues": "TEXT NOT NULL",
}
METADATA = {
    "item_id": "TEXT", "published_at": "TEXT", "duration_seconds": "REAL", "hashtags": "TEXT",
    **dict.fromkeys(COUNTS, "INTEGER"), **dict.fromkeys(TEXT, "TEXT"),
    "reddit_score": "INTEGER", "reddit_comments": "TEXT",
}
FEATURES = {
    "transcript": "TEXT", "transcript_words": "TEXT", "transcript_language": "TEXT",
    "scene_timestamps": "TEXT", "cuts_per_minute": "REAL", "loudness_lufs": "REAL",
    "audio_duration_seconds": "REAL", "silence_seconds": "REAL", "silence_ratio": "REAL",
    "speech_ratio_estimate": "REAL",
}
TRANSPORT = {"block_class": "TEXT", "lane": "TEXT", "attempt": "INTEGER", "proxy_id": "TEXT"}
ARCHIVE = {"retrieved_on": "TEXT", "digest": "TEXT"}
SCHEMA = REQUIRED | METADATA | FEATURES | TRANSPORT | ARCHIVE


def json_string(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


@contextmanager
def connect(path, *, writable=False):
    if writable:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path if writable else f"{path.resolve().as_uri()}?mode=ro",
                           uri=not writable, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        if writable:
            conn.execute("PRAGMA journal_mode=WAL")
            migrate(conn)
        yield conn
    finally:
        conn.close()


def migrate(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > 4:
            raise RuntimeError(f"Unsupported ledger schema version {version}")
        if version < 1:
            columns = ", ".join(f"{key} {value}" for key, value in (REQUIRED | METADATA).items())
            conn.execute(f"CREATE TABLE IF NOT EXISTS observations ({columns}, PRIMARY KEY (platform, item_key, sampled_at))")
            conn.execute("CREATE INDEX IF NOT EXISTS observations_time_idx ON observations(sampled_at)")
        if version < 2:
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(observations)")}
            for key, sql_type in FEATURES.items():
                if key not in existing:
                    conn.execute(f"ALTER TABLE observations ADD COLUMN {key} {sql_type}")
            conn.execute("PRAGMA user_version=2")
        if version < 3:
            for key, sql_type in TRANSPORT.items():
                conn.execute(f"ALTER TABLE observations ADD COLUMN {key} {sql_type}")
            conn.execute("PRAGMA user_version=3")
        if version < 4:
            for key, sql_type in ARCHIVE.items():
                conn.execute(f"ALTER TABLE observations ADD COLUMN {key} {sql_type}")
            conn.execute("""
                CREATE TABLE queue (
                    item_key TEXT NOT NULL, platform TEXT NOT NULL, canonical_url TEXT NOT NULL,
                    source_url TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending'
                        CHECK (state IN ('pending', 'inflight', 'done', 'blocked')),
                    attempts INTEGER NOT NULL DEFAULT 0, last_block_class TEXT,
                    available_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (platform, item_key)
                )
            """)
            conn.execute("CREATE INDEX queue_ready_idx ON queue(state, available_at)")
            conn.execute("CREATE TABLE apify_calls (digest TEXT PRIMARY KEY, attempted_at TEXT NOT NULL)")
            conn.execute("PRAGMA user_version=4")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def upsert(conn, record, *, queue_key=None):
    keys = tuple(SCHEMA)
    data = tuple(json_string(record[key]) if key in JSON_FIELDS and record.get(key) is not None
                 else record.get(key) for key in keys)
    unique = {"platform", "item_key", "sampled_at"}
    updates = ", ".join(f"{key}=excluded.{key}" for key in keys if key not in unique)
    with conn:
        conn.execute(f"INSERT INTO observations ({', '.join(keys)}) VALUES ({','.join('?' for _ in keys)}) "
                     f"ON CONFLICT (platform,item_key,sampled_at) DO UPDATE SET {updates}", data)
        if queue_key is not None:
            state = "done" if record["status"] == "ok" else "blocked"
            conn.execute("UPDATE queue SET state = ?, last_block_class = ? WHERE platform = ? AND item_key = ?",
                         (state, record["block_class"], record["platform"], queue_key))


def decoded(rows):
    for row in rows:
        record = dict(row)
        for field in TRANSPORT | ARCHIVE:
            record.setdefault(field, None)
        for field in JSON_FIELDS:
            if record[field] is not None:
                record[field] = json.loads(record[field])
        yield record


LATEST = """
SELECT o.*, row_number() OVER (
    PARTITION BY platform, item_key ORDER BY sampled_at DESC
) AS sample_rank
FROM observations AS o
"""


def latest(conn, platform=None):
    where = " AND platform = ?" if platform else ""
    rows = conn.execute(f"SELECT * FROM ({LATEST}) WHERE sample_rank = 1{where} ORDER BY sampled_at DESC",
                        (platform,) if platform else ())
    for row in decoded(rows):
        row.pop("sample_rank")
        yield row


def time_series(conn, platform, item_id):
    sql = "SELECT * FROM observations WHERE platform = ? AND item_key = ? ORDER BY sampled_at"
    return decoded(conn.execute(sql, (platform, f"id:{item_id}")))


def aggregates(conn, by):
    if by == "hashtag":
        source, key = "JOIN json_each(hashtags) AS tags", "tags.value"
    elif by == "creator":
        source, key = "", "creator_handle"
    else:
        raise ValueError("Expected hashtag or creator")
    sql = f"""
        SELECT platform, {key} AS niche, count(*) AS items, count(views) AS items_with_views,
               avg(views) AS mean_views, avg(likes) AS mean_likes, avg(comments_count) AS mean_comments
        FROM ({LATEST}) AS recent {source}
        WHERE sample_rank = 1 AND status = 'ok' AND {key} IS NOT NULL
        GROUP BY platform, {key}
        ORDER BY platform, items DESC, niche
    """
    return map(dict, conn.execute(sql))
