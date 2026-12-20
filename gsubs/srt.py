"""Subtitle cues: parse and write SRT, write WebVTT, slice by time range."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Cue:
    start: float
    end: float
    text: str

    def to_dict(self) -> dict:
        return {"start": round(self.start, 3), "end": round(self.end, 3), "text": self.text}


_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")


def _seconds(value: str) -> float:
    match = _TIME.search(value)
    if not match:
        raise ValueError(f"bad timestamp: {value!r}")
    h, m, s, ms = match.groups()
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def timestamp(seconds: float, separator: str = ",") -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02}{separator}{ms:03}"


def parse_srt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip().lstrip("\ufeff")):
        lines = [line for line in block.splitlines()]
        arrow = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if arrow is None:
            continue
        left, right = lines[arrow].split("-->", 1)
        try:
            start, end = _seconds(left), _seconds(right)
        except ValueError:
            continue
        body = "\n".join(line.strip() for line in lines[arrow + 1 :]).strip()
        if body:
            cues.append(Cue(start, end, body))
    return cues


def read_srt(path: Path) -> list[Cue]:
    return parse_srt(Path(path).read_text(encoding="utf-8", errors="replace"))


def format_srt(cues: list[Cue]) -> str:
    out = []
    for index, cue in enumerate(cues, 1):
        out.append(f"{index}\n{timestamp(cue.start)} --> {timestamp(cue.end)}\n{cue.text.strip()}\n")
    return "\n".join(out)


def format_vtt(cues: list[Cue]) -> str:
    out = ["WEBVTT", ""]
    for cue in cues:
        out.append(f"{timestamp(cue.start, '.')} --> {timestamp(cue.end, '.')}\n{cue.text.strip()}\n")
    return "\n".join(out)


def write_atomic(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_srt(path: Path, cues: list[Cue]) -> None:
    write_atomic(path, format_srt(cues))


def slice_cues(cues: list[Cue], start: float, end: float, min_overlap: float = 0.3) -> list[Cue]:
    """Cues that fall inside [start, end], re-timed so the range starts at 0.

    Used to cut a whole-film transcript into per-clip subtitles. A cue that is
    cut by the range keeps only its visible part, and is dropped when less than
    min_overlap seconds of it remain.
    """
    out: list[Cue] = []
    for cue in cues:
        a, b = max(cue.start, start), min(cue.end, end)
        if b - a < min_overlap:
            continue
        out.append(Cue(a - start, b - start, cue.text))
    return out
