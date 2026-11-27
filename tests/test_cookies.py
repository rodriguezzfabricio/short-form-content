from contextlib import redirect_stderr
import io
import os
from pathlib import Path
import tempfile
import time
import unittest

from shortform.core import config
from shortform.sources import yt_args


class CookiesTest(unittest.TestCase):
    def test_cookie_jar_validation_and_platform_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('youtube', 'tiktok', 'instagram'):
                jar = root / f'cookies-{name}.txt'
                jar.write_text('# Netscape HTTP Cookie File\n')
                jar.chmod(0o644)
                if name == 'tiktok':
                    os.utime(jar, (time.time() - 172800,) * 2)
            local = root / 'config.local.toml'
            local.write_text('[auth]\ncookie_max_age_days = 1\n[auth.cookie_jars]\n' + ''.join(
                f'{name} = "cookies-{name}.txt"\n' for name in ('youtube', 'tiktok', 'instagram')))
            warnings = io.StringIO()
            with redirect_stderr(warnings):
                settings = config(local)
            self.assertIn('tiktok cookie jar is older than 1 days', warnings.getvalue())
            for name in ('youtube', 'tiktok', 'instagram'):
                jar = root / f'cookies-{name}.txt'
                args = yt_args(settings, name, cookies=True)
                self.assertEqual(args[args.index('--cookies') + 1], str(jar.resolve()))
                self.assertEqual(jar.stat().st_mode & 0o777, 0o600)
                self.assertNotIn('--cookies', yt_args(settings, name))
            self.assertNotIn('--cookies', yt_args(settings, 'reddit', cookies=True))
