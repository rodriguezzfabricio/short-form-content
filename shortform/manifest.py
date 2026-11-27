"""Compact, credential-free metrics for one scraper run."""
from collections import Counter
import json
import math
from pathlib import Path
import sys
from threading import Lock
from uuid import uuid4

from .core import timestamp


def percentiles(samples):
    ordered = sorted(samples)
    return {f'p{percentile}': round(ordered[math.ceil(len(ordered) * percentile / 100) - 1], 3)
            if ordered else None for percentile in (50, 95)}


class RunManifest:
    def __init__(self):
        self.started_at = timestamp(now=True)
        self.lock = Lock()
        self.attempts = Counter()
        self.http_attempts = Counter()
        self.statuses = Counter()
        self.classes = Counter()
        self.latencies = []
        self.bytes = 0
        self.rate_limit_waits = []
        self.rate_limit_parks = 0

    def attempt(self, lane):
        with self.lock:
            self.attempts[lane] += 1

    def http(self, lane, code, block, elapsed, size):
        with self.lock:
            self.http_attempts[lane] += 1
            if code:
                self.statuses[str(code)] += 1
            self.classes[block or f'{code // 100}xx'] += 1
            self.latencies.append(elapsed * 1000)
            self.bytes += size

    def rate_limit(self, seconds, parked):
        with self.lock:
            self.rate_limit_waits.append(seconds)
            self.rate_limit_parks += parked

    def write(self, directory, command):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        run_id = self.started_at.replace(':', '') + '-' + uuid4().hex[:10]
        path = directory / f'{run_id}.json'
        staging = path.with_suffix('.tmp')
        manifest = {
            'command': command, 'started_at': self.started_at, 'finished_at': timestamp(now=True),
            'attempts_by_lane': dict(self.attempts), 'http_attempts_by_lane': dict(self.http_attempts),
            'http_statuses': dict(self.statuses), 'http_classes': dict(self.classes),
            'http_latency_ms': percentiles(self.latencies), 'http_body_bytes': self.bytes,
            'rate_limit_wait_seconds': {**percentiles(self.rate_limit_waits),
                                        'max': max(self.rate_limit_waits, default=None),
                                        'count': len(self.rate_limit_waits), 'parked': self.rate_limit_parks},
        }
        try:
            staging.write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            staging.replace(path)
        finally:
            staging.unlink(missing_ok=True)
        print(f"sf: {sum(self.attempts.values())} lane attempts, {sum(self.http_attempts.values())} HTTP requests, "
              f"{len(self.rate_limit_waits)} rate limits, {self.rate_limit_parks} parks. {path}", file=sys.stderr)
        return path
