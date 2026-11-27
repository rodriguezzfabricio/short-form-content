"""Range-aware media input, shared decoded audio, and keyframe scene analysis."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import re
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit

from .features import (audio_metrics, completed, decode_audio, decoded_duration, duration_cap,
                       input_args, retain_video, transcribe)
from .network import FetchError, diagnostic
from .sources import Media


def ffmpeg_input(settings, stream, *, keyframes=False):
    args = input_args(stream, settings['http_timeout'])
    options = ['-skip_frame', 'nokey'] if keyframes else []
    if urlsplit(stream.url).scheme in {'http', 'https'}:
        # FFmpeg issues Range requests for seekable media and auto-detects servers that return 200.
        options += ['-multiple_requests', '1']
    return [settings['bin']['ffmpeg'], '-hide_banner', '-nostdin', '-loglevel', 'info',
            '-filter_threads', '1', *options, *args]


def remote_audio(settings, stream, output):
    timeout = settings['media']['timeout_seconds']
    command = ffmpeg_input(settings, stream) + [
        '-map', '0:a:0', '-vn', '-t', duration_cap(settings), '-threads', '1', '-c:a', 'flac', '-y', str(output),
    ]
    completed(command, timeout)
    decoded_duration(settings, output)


@contextmanager
def decoded_audio(settings, stream, record, network):
    options = settings['media']
    key = record['item_id']
    if not key:
        with tempfile.TemporaryDirectory(prefix='shortform-audio-') as directory:
            output = Path(directory) / 'audio.flac'
            network.pace(record['platform'])
            remote_audio(settings, stream, output)
            yield output
        return
    namespace = f"flac-v1\0{record['platform']}\0{key}\0{options['max_duration_seconds']}"
    folder = options['retained_dir'] / '.audio-cache'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / f'{sha256(namespace.encode()).hexdigest()}.flac'
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        max_age = options['audio_cache_hours'] * 3600
        if not path.is_file() or time.time() - path.stat().st_mtime >= max_age:
            with tempfile.TemporaryDirectory(dir=folder) as directory:
                staging = Path(directory) / 'audio.flac'
                network.pace(record['platform'])
                remote_audio(settings, stream, staging)
                staging.chmod(0o600)
                staging.replace(path)
        yield path


def keyframe_scenes(settings, stream, duration=None):
    import cv2
    from scenedetect import ContentDetector, FrameTimecode

    options = settings['media']
    detector = ContentDetector(threshold=options['scene_threshold'], min_scene_len=240)
    filters = ('select=eq(pict_type\\,I),scale=320:320:force_original_aspect_ratio=decrease,'
               'pad=320:320:(ow-iw)/2:(oh-ih)/2')
    cuts = []
    with tempfile.TemporaryDirectory(prefix='shortform-keyframes-') as directory:
        pattern = str(Path(directory) / 'frame-%012d.png')
        command = ffmpeg_input(settings, stream, keyframes=True) + [
            '-map', '0:v:0', '-an', '-t', duration_cap(settings), '-vf', filters,
            '-fps_mode', 'passthrough', '-enc_time_base', '1:1000', '-threads', '1',
            '-f', 'image2', '-frame_pts', '1', pattern,
        ]
        process = completed(command, options['timeout_seconds'])
        frames = sorted((int(path.stem.removeprefix('frame-')), path) for path in Path(directory).glob('frame-*.png'))
        if not frames:
            raise FetchError('Video did not expose a decodable keyframe')
        duration_match = re.search(r'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', process.stderr)
        if duration_match:
            hours, minutes, seconds = map(float, duration_match.groups())
            duration = hours * 3600 + minutes * 60 + seconds
        last_seconds = frames[-1][0] / 1000
        duration = max(duration or 0, last_seconds)
        if not 0 < duration <= options['max_duration_seconds'] + 0.1:
            raise FetchError('Video duration is empty or exceeds the configured feature limit')
        for pts, path in frames:
            image = cv2.imread(str(path))
            if image is None:
                raise FetchError('Video decoder returned an unreadable keyframe')
            timecode = FrameTimecode(max(0, pts), fps=1000.0)
            cuts.extend(detector.process_frame(timecode, image))
        cuts.extend(detector.post_process(timecode))
    return {'scene_timestamps': [round(cut.seconds, 3) for cut in cuts],
            'cuts_per_minute': round(len(cuts) * 60 / duration, 4)}


def analyze(record, result, settings, network, *, words, features, keep_video):
    def run(stage, operation, *, remote=False):
        try:
            if remote:
                network.pace(record['platform'])
            data = operation()
            if data is not None:
                record.update(data)
        except (FetchError, ValueError, TypeError, KeyError, OSError, ImportError) as exc:
            record['issues'].append({'source': stage, 'message': diagnostic(exc)})

    if (words or features) and (record['duration_seconds'] or 0) > settings['media']['max_duration_seconds']:
        record['issues'].append({'source': 'features', 'message': 'Item exceeds the configured feature duration limit'})
        words = features = False
    if words or features:
        if result.audio:
            def audio_stage():
                with decoded_audio(settings, result.audio, record, network) as cached, tempfile.TemporaryDirectory() as work:
                    output = Path(work) / 'speech.wav'
                    log = decode_audio(settings, Media(str(cached)), output, measure=features)
                    duration = decoded_duration(settings, output)
                    if features:
                        run('audio-metrics', lambda: audio_metrics(duration, log))
                    if words:
                        run('faster-whisper', lambda: transcribe(settings, output))

            run('ffmpeg-audio', audio_stage)
        else:
            record['issues'].append({'source': 'audio', 'message': 'No audio stream was exposed'})
    if features:
        if result.video:
            run('PySceneDetect', lambda: keyframe_scenes(settings, result.video, record['duration_seconds']), remote=True)
        else:
            record['issues'].append({'source': 'scenes', 'message': 'No video stream was exposed'})
    if keep_video:
        run('retain-video', lambda: retain_video(settings, result.audio, result.video, record), remote=True)
