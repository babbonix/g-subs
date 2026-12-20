"""Transcription engines. Each turns a 16 kHz mono WAV into raw segments.

whisper.cpp is the default: on the benchmark (9 Greek clips, 5 min of audio)
large-v3 q5_0 made 5.9% word errors in 2 min on the mini PC's integrated GPU,
against 23.8% in 30 min for the openai-whisper medium CLI. It uses Vulkan on
AMD/Intel, Metal on a Mac, CUDA where built for it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .audio import cut_wav
from .cleanup import is_hallucination, suspicious
from .srt import Cue

MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{name}.bin"


@dataclass
class Preset:
    """A model and decoding settings, chosen on the Pareto front of time, energy and errors."""

    name: str
    model: str  # ggml model name, e.g. large-v3-q5_0
    beam: int
    threads: int
    label: str
    extra: list[str] = field(default_factory=list)


PRESETS: dict[str, Preset] = {
    "qualita": Preset("qualita", "large-v3-q5_0", 5, 4, "Qualità: large-v3, la scelta consigliata"),
    "veloce": Preset("veloce", "large-v3-turbo-q8_0", 5, 4, "Veloce: turbo, circa 2,5 volte più rapido, qualche errore in più"),
}
DEFAULT_PRESET = "qualita"


def model_path(name: str, models_dir: Path, download: bool = True) -> Path:
    path = Path(models_dir) / f"ggml-{name}.bin"
    if path.is_file() and path.stat().st_size > 1_000_000:
        return path
    if not download:
        raise FileNotFoundError(f"Model not found: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"  downloading {name} to {path} (one time)...", flush=True)
    tmp = path.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL.format(name=name), tmp)
    if tmp.stat().st_size < 1_000_000:
        tmp.unlink()
        raise RuntimeError(f"No such whisper.cpp model: {name}")
    tmp.replace(path)
    return path


def find_whisper_cli(value: str | None = None) -> str | None:
    for candidate in (value, os.environ.get("WHISPER_CPP_CLI"), "whisper-cli", "whisper-cpp"):
        if candidate and (found := shutil.which(candidate) or (Path(candidate).is_file() and candidate)):
            return str(found)
    return None


class WhisperCpp:
    def __init__(self, cli: str, model: Path, preset: Preset, language: str = "el", prompt: str = ""):
        self.cli, self.model, self.preset, self.language, self.prompt = cli, Path(model), preset, language, prompt

    def _run(self, wav: Path, extra: list[str]) -> list[Cue]:
        with tempfile.TemporaryDirectory(prefix="gsubs-") as tmp:
            out = Path(tmp) / "out"
            command = [
                self.cli, "-m", str(self.model), "-f", str(wav), "-l", self.language,
                "-bs", str(self.preset.beam), "-t", str(self.preset.threads), "-oj", "-of", str(out), "-np",
                *self.preset.extra, *extra,
            ]
            if self.prompt:
                command += ["--prompt", self.prompt]
            result = subprocess.run(command, capture_output=True, text=True, errors="replace")
            if result.returncode != 0:
                tail = "\n".join(result.stderr.strip().splitlines()[-5:])
                raise RuntimeError(f"whisper-cli failed ({result.returncode}): {tail}")
            data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8", errors="replace"))
        cues = []
        for item in data.get("transcription", []):
            text = (item.get("text") or "").strip()
            offsets = item.get("offsets") or {}
            if text:
                cues.append(Cue(offsets.get("from", 0) / 1000, offsets.get("to", 0) / 1000, text))
        return cues

    def transcribe(self, wav: Path) -> list[Cue]:
        return self._run(wav, [])

    def retry_span(self, wav: Path, start: float, end: float) -> list[Cue]:
        """Transcribe one stretch again with some sampling noise and no carried context.

        large-v3 sometimes writes a subtitle credit over music and swallows the
        dialogue under it. Re-decoding that stretch alone, at a higher
        temperature, recovered every line on the benchmark.
        """
        with tempfile.TemporaryDirectory(prefix="gsubs-") as tmp:
            piece = Path(tmp) / "span.wav"
            cut_wav(wav, piece, max(0.0, start - 0.2), end + 0.2)
            for temperature in ("0.2", "0.5"):
                cues = self._run(piece, ["-tp", temperature, "-mc", "0"])
                if cues and not any(is_hallucination(c.text) for c in cues):
                    offset = max(0.0, start - 0.2)
                    return [Cue(c.start + offset, c.end + offset, c.text) for c in cues]
        return []


def guard(engine, wav: Path, segments: list[Cue], log: Callable[[str], None] = print) -> tuple[list[Cue], int]:
    """Replace suspicious segments with a fresh transcription of their span."""
    out: list[Cue] = []
    retried = 0
    for segment in segments:
        if not suspicious(segment):
            out.append(segment)
            continue
        retried += 1
        log(f"    guard: re-transcribing {segment.start:.1f}-{segment.end:.1f}s ({segment.text[:40]!r})")
        out.extend(engine.retry_span(wav, segment.start, segment.end))
    return out, retried


class FasterWhisper:
    """faster-whisper (CTranslate2), CPU int8. Slower than whisper.cpp on a GPU, same quality with VAD + guard."""

    def __init__(self, model: str = "large-v3", language: str = "el", prompt: str = "", threads: int = 8):
        from faster_whisper import WhisperModel  # optional dependency

        self.model = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)
        self.language, self.prompt = language, prompt

    def _run(self, audio, **options) -> list[Cue]:
        segments, _info = self.model.transcribe(
            str(audio), language=self.language, beam_size=5, condition_on_previous_text=False,
            initial_prompt=self.prompt or None, **options,
        )
        return [Cue(s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]

    def transcribe(self, wav: Path) -> list[Cue]:
        return self._run(wav, vad_filter=True)

    def retry_span(self, wav: Path, start: float, end: float) -> list[Cue]:
        with tempfile.TemporaryDirectory(prefix="gsubs-") as tmp:
            piece = Path(tmp) / "span.wav"
            cut_wav(wav, piece, max(0.0, start - 0.2), end + 0.2)
            cues = self._run(piece, vad_filter=False, temperature=[0.2, 0.4, 0.6])
        offset = max(0.0, start - 0.2)
        return [Cue(c.start + offset, c.end + offset, c.text) for c in cues if not is_hallucination(c.text)]
