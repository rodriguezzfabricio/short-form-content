from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

from shortform.core import config, identify
from shortform.media import decoded_audio, keyframe_scenes
from shortform.network import Network
from shortform.pipeline import build_record
from shortform.sources import Media


class MediaTest(unittest.TestCase):
    def test_range_requests_keyframe_timestamps_and_audio_cache(self):
        settings = config()
        ffmpeg = settings['bin']['ffmpeg']
        if not shutil.which(ffmpeg):
            self.skipTest('FFmpeg is not installed')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.mp4'
            settings['media']['retained_dir'] = Path(directory) / 'media'
            settings['rate_seconds']['youtube'] = 0
            subprocess.run([
                ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=white:size=160x90:rate=8:duration=1',
                '-f', 'lavfi', '-i', 'color=black:size=160x90:rate=8:duration=1',
                '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]', '-map', '2:a:0',
                '-c:v', 'libx264', '-g', '8', '-keyint_min', '8', '-sc_threshold', '0', '-threads', '1',
                '-c:a', 'aac', str(path),
            ], check=True, timeout=15)
            content = path.read_bytes()
            ranges = []

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    requested = self.headers.get('Range', '')
                    ranges.append(requested)
                    match = re.fullmatch(r'bytes=(\d+)-(\d*)', requested)
                    start = int(match[1]) if match else 0
                    end = min(len(content), int(match[2]) + 1) if match and match[2] else len(content)
                    self.send_response(206 if match else 200)
                    self.send_header('Accept-Ranges', 'bytes')
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Content-Length', str(end - start))
                    if match:
                        self.send_header('Content-Range', f'bytes {start}-{end - 1}/{len(content)}')
                    self.end_headers()
                    self.wfile.write(content[start:end])

                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                stream = Media(f'http://127.0.0.1:{server.server_port}/fixture.mp4')
                network = Network(settings)
                record = build_record(identify('https://www.youtube.com/shorts/IW8j1nNe5xk'))
                with decoded_audio(settings, stream, record, network) as first:
                    self.assertTrue(first.is_file())
                self.assertTrue(any(value.startswith('bytes=') for value in ranges))
                fetched = len(ranges)
                with decoded_audio(settings, stream, record, network) as cached:
                    self.assertEqual(cached, first)
                self.assertEqual(len(ranges), fetched)
                scenes = keyframe_scenes(settings, stream, duration=2)
                self.assertEqual(scenes['scene_timestamps'], [1.0])
                self.assertEqual(scenes['cuts_per_minute'], 30.0)
            finally:
                server.shutdown()
                thread.join(timeout=2)
                server.server_close()
