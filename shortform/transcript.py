"""Isolate Whisper's native libraries from OpenCV in the parent process."""
import json
import os
import sys
import wave


def main():
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    import numpy as np
    from faster_whisper import WhisperModel

    path, model_name, threads = sys.argv[1:]
    model = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=int(threads))
    with wave.open(path, "rb") as stream:
        if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Whisper input must be mono 16 kHz, 16-bit PCM")
        audio = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(np.float32)
    segments, info = model.transcribe(audio / 32768.0, word_timestamps=True, vad_filter=True, beam_size=1)
    transcript, words = [], []
    for segment in segments:
        transcript.append(segment.text)
        for word in segment.words or ():
            if word.start is not None and word.end is not None:
                words.append({"word": word.word.strip(), "start": round(word.start, 3), "end": round(word.end, 3)})
    print(json.dumps({"transcript": "".join(transcript).strip(), "transcript_words": words,
                      "transcript_language": info.language if words else None}, ensure_ascii=False))


if __name__ == "__main__":
    main()
