"""Stream remote media through FFmpeg, with bounded temporary audio and no video file."""
from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading

from .network import FetchError, diagnostic


def input_args(stream, timeout):
    headers = "".join(f"{key}: {value}\r\n" for key, value in stream.headers.items()
                      if "\r" not in str(value) and "\n" not in str(value) and ":" not in str(key))
    return ["-rw_timeout", str(int(timeout * 1_000_000)),
            *(["-headers", headers] if headers else []), "-i", stream.url]


def completed(command, timeout):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise FetchError(f"{Path(command[0]).name} timed out after {timeout:g} seconds") from None
    except OSError as exc:
        raise FetchError(f"{Path(command[0]).name}: {diagnostic(exc)}") from None
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        raise FetchError(diagnostic(lines[-1] if lines else "Media subprocess failed"))
    return result


def ffmpeg(settings, stream):
    return [settings["bin"]["ffmpeg"], "-hide_banner", "-nostdin", "-loglevel", "info",
            *input_args(stream, settings["http_timeout"])]


def duration_cap(settings):
    return str(settings["media"]["max_duration_seconds"] + 1)


def decode_audio(settings, stream, output, *, measure):
    media = settings["media"]
    command = ffmpeg(settings, stream) + ["-map", "0:a:0", "-vn", "-t", duration_cap(settings)]
    if measure:
        filters = f'silencedetect=noise={media["silence_db"]}dB:d={media["silence_min_seconds"]},loudnorm=print_format=json'
        command += ["-af", filters]
    command += ["-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", "-y", str(output)]
    return completed(command, media["timeout_seconds"]).stderr


def decoded_duration(settings, output):
    probe = completed([settings["bin"]["ffprobe"], "-v", "error", "-show_entries", "format=duration",
                       "-of", "json", str(output)], settings["http_timeout"])
    duration = float(json.loads(probe.stdout)["format"]["duration"])
    if not 0 < duration <= settings["media"]["max_duration_seconds"] + 0.1:
        raise FetchError("Audio duration is empty or exceeds the configured feature limit")
    return duration


def audio_metrics(duration, log):
    silence = sum(float(value) for value in re.findall(r"silence_duration:\s*([\d.]+)", log))
    silence = min(duration, silence)
    loudness = re.findall(r'"input_i"\s*:\s*"([^"]+)"', log)
    value = float(loudness[-1]) if loudness and loudness[-1] not in {"-inf", "inf", "nan"} else None
    return {
        "audio_duration_seconds": round(duration, 4),
        "silence_seconds": round(silence, 4),
        "silence_ratio": round(silence / duration, 6),
        "speech_ratio_estimate": round(1 - silence / duration, 6),
        "loudness_lufs": value,
    }


def probe_duration(settings, stream):
    command = [settings["bin"]["ffprobe"], "-v", "error", *input_args(stream, settings["http_timeout"]),
               "-show_entries", "format=duration", "-of", "json"]
    result = completed(command, settings["http_timeout"])
    value = json.loads(result.stdout).get("format", {}).get("duration")
    try:
        duration = float(value)
    except (ValueError, TypeError):
        raise FetchError("Container did not expose a media duration") from None
    if not math.isfinite(duration) or duration <= 0:
        raise FetchError("Container did not expose a positive media duration")
    return duration


def transcribe(settings, output):
    media = settings["media"]
    process = completed([sys.executable, "-m", "shortform.transcript", str(output), media["whisper_model"],
                         str(media["whisper_threads"])], media["timeout_seconds"])
    return json.loads(process.stdout)


@contextmanager
def frame_stream(command, timeout):
    with tempfile.TemporaryFile() as log:
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log)
        except OSError as exc:
            raise FetchError(diagnostic(exc)) from None
        timed_out = threading.Event()

        def abort():
            timed_out.set()
            if process.poll() is None:
                process.kill()

        timer = threading.Timer(timeout, abort)
        timer.start()
        try:
            yield process.stdout
            if process.wait() or timed_out.is_set():
                log.seek(0)
                lines = log.read().decode(errors="replace").strip().splitlines()
                raise FetchError("Video decode timed out" if timed_out.is_set()
                                 else diagnostic(lines[-1] if lines else "Video decode failed"))
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
            process.stdout.close()
            process.wait()
            timer.join()


def scenes(settings, stream):
    import numpy as np
    from scenedetect import ContentDetector, FrameTimecode

    options = settings["media"]
    fps, size = float(options["scene_fps"]), 320
    detector = ContentDetector(threshold=options["scene_threshold"], min_scene_len=max(1, round(fps * 0.24)))
    filters = f"fps={fps},scale={size}:{size}:force_original_aspect_ratio=decrease,pad={size}:{size}:(ow-iw)/2:(oh-ih)/2"
    command = ffmpeg(settings, stream) + [
        "-map", "0:v:0", "-an", "-t", duration_cap(settings), "-vf", filters,
        "-threads", "1", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
    ]
    cuts, count = [], 0
    frame_size = size * size * 3
    with frame_stream(command, options["timeout_seconds"]) as pipe:
        while frame := pipe.read(frame_size):
            if len(frame) != frame_size:
                raise FetchError("Video decoder returned a partial frame")
            image = np.frombuffer(frame, dtype=np.uint8).reshape(size, size, 3)
            cuts.extend(detector.process_frame(FrameTimecode(count, fps=fps), image))
            count += 1
    if not count or count / fps > options["max_duration_seconds"] + 0.1:
        raise FetchError("Video is empty or exceeds the configured feature limit")
    cuts.extend(detector.post_process(FrameTimecode(count - 1, fps=fps)))
    return {"scene_timestamps": [round(cut.get_seconds(), 3) for cut in cuts],
            "cuts_per_minute": round(len(cuts) * 60 * fps / count, 4)}


def retain_video(settings, audio, video, record):
    if not video:
        raise FetchError("No video stream was exposed")
    folder = settings["media"]["retained_dir"]
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]", "_", record["item_id"] or record["sampled_at"])
    target = folder / f'{record["platform"]}-{name}.mkv'
    with tempfile.TemporaryDirectory(dir=folder) as work:
        staging = Path(work) / "media.mkv"
        command = ffmpeg(settings, video)
        if audio and audio.url != video.url:
            command.extend(input_args(audio, settings["http_timeout"]))
            maps = ["-map", "0:v:0", "-map", "1:a:0?"]
        else:
            maps = ["-map", "0:v:0", "-map", "0:a:0?"]
        completed(command + maps + ["-c", "copy", "-y", str(staging)], settings["media"]["timeout_seconds"])
        staging.replace(target)


def analyze(record, result, settings, network, *, words, features, keep_video):
    def run(stage, operation, *, remote=False):
        try:
            if remote:
                network.pace(record["platform"])
            data = operation()
            if data is not None:
                record.update(data)
        except (FetchError, ValueError, KeyError, OSError, ImportError) as exc:
            record["issues"].append({"source": stage, "message": diagnostic(exc)})

    if (words or features) and (record["duration_seconds"] or 0) > settings["media"]["max_duration_seconds"]:
        record["issues"].append({"source": "features", "message": "Item exceeds the configured feature duration limit"})
        words = features = False
    if words or features:
        if result.audio:
            with tempfile.TemporaryDirectory(prefix="shortform-audio-") as directory:
                output = Path(directory) / "speech.wav"

                def audio_stage():
                    log = decode_audio(settings, result.audio, output, measure=features)
                    duration = decoded_duration(settings, output)
                    if features:
                        run("audio-metrics", lambda: audio_metrics(duration, log))
                    if words:
                        run("faster-whisper", lambda: transcribe(settings, output))

                run("ffmpeg-audio", audio_stage, remote=True)
        else:
            record["issues"].append({"source": "audio", "message": "No audio stream was exposed"})
    if features:
        if result.video:
            run("PySceneDetect", lambda: scenes(settings, result.video), remote=True)
        else:
            record["issues"].append({"source": "scenes", "message": "No video stream was exposed"})
    if keep_video:
        run("retain-video", lambda: retain_video(settings, result.audio, result.video, record), remote=True)
