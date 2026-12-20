"""ffmpeg helpers: probe, extract 16 kHz mono audio, plan chunks at silences."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

SAMPLE_RATE = 16000


def probe_duration(path: Path) -> float | None:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            check=True, capture_output=True, text=True,
        )
        return float(json.loads(result.stdout)["format"]["duration"])
    except (subprocess.CalledProcessError, KeyError, ValueError, json.JSONDecodeError):
        return None


def has_audio(path: Path) -> bool:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    return bool(result.stdout.strip())


def extract_audio(source: Path, target: Path) -> None:
    """Any video or audio file to 16 kHz mono. FLAC keeps it lossless at about half the size of WAV."""
    target.parent.mkdir(parents=True, exist_ok=True)
    codec = ["-c:a", "flac"] if target.suffix == ".flac" else ["-c:a", "pcm_s16le"]
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
         "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(SAMPLE_RATE), *codec, str(target)],
        check=True,
    )


def cut_wav(source: Path, target: Path, start: float, end: float) -> None:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}",
         "-i", str(source), "-t", f"{max(end - start, 0.1):.3f}", "-ac", "1", "-ar", str(SAMPLE_RATE),
         "-c:a", "pcm_s16le", str(target)],
        check=True,
    )


def silences(source: Path, noise_db: int = -35, min_len: float = 0.35) -> list[tuple[float, float]]:
    """Silent stretches, from ffmpeg's silencedetect. Cheap: about 1 s per 10 min of audio."""
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(source), "-af",
         f"silencedetect=noise={noise_db}dB:d={min_len}", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    out: list[tuple[float, float]] = []
    start = None
    for line in result.stderr.splitlines():
        if m := re.search(r"silence_start: (-?[\d.]+)", line):
            start = max(0.0, float(m.group(1)))
        elif (m := re.search(r"silence_end: ([\d.]+)", line)) and start is not None:
            out.append((start, float(m.group(1))))
            start = None
    return out


def plan_chunks(duration: float, quiet: list[tuple[float, float]], target: float = 600.0, slack: float = 90.0) -> list[tuple[float, float]]:
    """Split [0, duration] into pieces of about `target` seconds, cut in the middle of a silence.

    Whisper reads 30 s windows anyway, so chunking costs no accuracy when the
    cut falls where nobody speaks. It buys progress, a temperature check between
    pieces, and a restart that resumes instead of starting over.
    """
    if duration <= target + slack:
        return [(0.0, duration)]
    cuts = [0.0]
    while duration - cuts[-1] > target + slack:
        ideal = cuts[-1] + target
        options = [(a, b) for a, b in quiet if ideal - slack <= (a + b) / 2 <= ideal + slack]
        if options:
            a, b = max(options, key=lambda s: (s[1] - s[0]) - abs((s[0] + s[1]) / 2 - ideal) / 60)
            cuts.append((a + b) / 2)
        else:
            cuts.append(ideal)
    cuts.append(duration)
    return list(zip(cuts[:-1], cuts[1:]))
