"""From an audio or video file to subtitle cues: chunk, transcribe, guard, format.

Shared by make_subtitles.py (local) and the transcription service on the mini PC.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from .audio import cut_wav, plan_chunks, probe_duration, silences
from .cleanup import Glossary, format_cues
from .engines import guard
from .srt import Cue

Progress = Callable[[float, str], None]


def transcribe_audio(
    audio: Path,
    engine,
    workdir: Path,
    glossary: Glossary | None = None,
    progress: Progress | None = None,
    before_chunk: Callable[[], None] | None = None,
    chunk_seconds: float = 600.0,
    log: Callable[[str], None] = print,
) -> tuple[list[Cue], dict]:
    """Transcribe a 16 kHz mono file (FLAC or WAV) in silence-aligned chunks.

    Each finished chunk is saved in workdir, so a stopped job resumes where it
    stopped. Returns the formatted cues and a few numbers about the run.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    progress = progress or (lambda fraction, note: None)
    duration = probe_duration(audio) or 0.0
    plan_file = workdir / "chunks.json"
    if plan_file.is_file():
        chunks = [tuple(c) for c in json.loads(plan_file.read_text())]
    else:
        quiet = silences(audio) if duration > chunk_seconds else []
        chunks = plan_chunks(duration, quiet, chunk_seconds)
        plan_file.write_text(json.dumps(chunks))

    stats = {"duration": duration, "chunks": len(chunks), "retried": 0, "seconds": 0.0}
    segments: list[Cue] = []
    done_audio = 0.0
    for index, (start, end) in enumerate(chunks):
        saved = workdir / f"chunk_{index:03}.json"
        if saved.is_file():
            data = json.loads(saved.read_text(encoding="utf-8"))
            stats["retried"] += data.get("retried", 0)
            stats["seconds"] += data.get("seconds", 0.0)
        else:
            if before_chunk:
                before_chunk()
            progress(done_audio / max(duration, 1), f"parte {index + 1} di {len(chunks)}")
            wav = workdir / "chunk.wav"
            cut_wav(audio, wav, start, end)
            began = time.monotonic()
            try:
                raw = engine.transcribe(wav)
                raw, retried = guard(engine, wav, raw, log)
            finally:
                wav.unlink(missing_ok=True)
            took = round(time.monotonic() - began, 1)
            data = {"segments": [c.to_dict() for c in raw], "retried": retried, "seconds": took}
            saved.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            stats["retried"] += retried
            stats["seconds"] += took
        segments.extend(Cue(s["start"] + start, s["end"] + start, s["text"]) for s in data["segments"])
        done_audio += end - start
        progress(done_audio / max(duration, 1), f"parte {index + 1} di {len(chunks)} fatta")

    stats["seconds"] = round(stats["seconds"], 1)  # GPU time over all parts, across restarts
    segments = [s for s in segments if s.end > s.start]
    return format_cues(segments, glossary), stats
