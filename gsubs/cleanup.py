"""Hallucination guard, glossary and subtitle line formatting.

Everything here works on plain segments (start, end, text) so it is shared by
every engine: whisper.cpp, faster-whisper, openai-whisper and the service.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .srt import Cue

# Lines Whisper invents over music, silence or noise. Most are credits of
# subtitle groups learned from training data ("Υπότιτλοι AUTHORWAVE"), or the
# YouTube outro. Seen on large-v3 and turbo on the Zootopia 2 clips.
HALLUCINATION = re.compile(
    r"υπότιτλ|υποτιτλ|authorwave|subtitles?\b|sous-titr|untertitel|"
    r"ευχαριστώ που (με |μας )?παρακολουθ|ευχαριστούμε που παρακολουθ|"
    r"amara\.org|συνδρομ|subscribe|like and subscribe",
    re.IGNORECASE,
)
NON_SPEECH = re.compile(r"^[\s\W♪♫…_-]*$")

MAX_LINE = 42  # characters per subtitle line (Netflix guideline)
MAX_LINES = 2
MAX_CPS = 20.0  # characters per second a viewer can read
MAX_DURATION = 7.0
MIN_DURATION = 0.8


def is_hallucination(text: str) -> bool:
    return bool(HALLUCINATION.search(text))


def is_empty(text: str) -> bool:
    return bool(NON_SPEECH.match(text))


def suspicious(segment: Cue) -> bool:
    """A segment worth transcribing again: an invented credit, or one line stretched over a long span."""
    duration = segment.end - segment.start
    return is_hallucination(segment.text) or (duration > 12 and len(segment.text) < duration * 2)


# --- glossary ---------------------------------------------------------------


@dataclass
class Glossary:
    """Names and fixed spellings for one film.

    A text file, one entry per line:

        Τζούντι Χοπς                 # canonical spelling, also fed to the model as a hint
        Τζούτι Χόμπς => Τζούντι Χοπς  # a known wrong form and its fix
        λήθος => λίθος
    """

    terms: list[str]
    fixes: list[tuple[re.Pattern, str]]

    @classmethod
    def parse(cls, text: str) -> "Glossary":
        terms: list[str] = []
        fixes: list[tuple[re.Pattern, str]] = []
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if "=>" in line:
                wrong, right = (part.strip() for part in line.split("=>", 1))
                if wrong and right:
                    fixes.append((_word_pattern(wrong), right))
                    if right[:1].isupper():  # a name: also a hint for the model
                        terms.append(right)
            else:
                terms.append(line)
        return cls(list(dict.fromkeys(terms)), fixes)

    @classmethod
    def load(cls, path: Path | None) -> "Glossary":
        if path and Path(path).is_file():
            return cls.parse(Path(path).read_text(encoding="utf-8"))
        return cls([], [])

    def prompt(self, limit: int = 600) -> str:
        """A short Greek hint with the names, for Whisper's initial prompt."""
        if not self.terms:
            return ""
        text = "Ονόματα: " + ", ".join(self.terms) + "."
        return text[:limit]

    def apply(self, text: str) -> str:
        for pattern, right in self.fixes:
            text = pattern.sub(right, text)
        return text


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def _word_pattern(word: str) -> re.Pattern:
    # Match regardless of accents and case: "Τζουτι" also fixes "Τζούτι".
    chars = []
    for char in word:
        base = _fold(char)
        if char.isspace():
            chars.append(r"\s+")
        elif base and base != char.lower():
            chars.append(f"[{re.escape(char)}{re.escape(char.lower())}{re.escape(base)}{re.escape(base.upper())}]")
        else:
            chars.append(re.escape(char))
    return re.compile(r"(?<!\w)" + "".join(chars) + r"(?!\w)", re.IGNORECASE)


# --- formatting ---------------------------------------------------------------


def _wrap(words: list[str], width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def _balanced_two_lines(text: str) -> str:
    """Split one cue's text in two lines of similar length, preferring punctuation."""
    if len(text) <= MAX_LINE:
        return text
    words = text.split()
    best, best_score = None, None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        if len(a) > MAX_LINE or len(b) > MAX_LINE:
            continue
        score = abs(len(a) - len(b)) - (12 if a.endswith((",", ".", "!", ";", "?", ":")) else 0)
        if best_score is None or score < best_score:
            best, best_score = f"{a}\n{b}", score
    return best or "\n".join(_wrap(words, MAX_LINE))


def _split_segment(segment: Cue) -> list[Cue]:
    """Cut a long segment into cues that fit two lines and a readable speed.

    Times are spread over the words in proportion to their length: whisper.cpp
    gives no reliable word timing for Greek, and this is close enough to keep
    each half on screen while it is spoken.
    """
    text = " ".join(segment.text.split())
    duration = max(segment.end - segment.start, 0.01)
    limit = int(MAX_LINE * MAX_LINES * 0.9)  # word breaks rarely allow two full lines
    whole = _balanced_two_lines(text)
    if whole.count("\n") < MAX_LINES and duration <= MAX_DURATION:
        return [Cue(segment.start, segment.end, whole)]

    words = text.split()
    pieces = max(
        -(-len(text) // limit),  # ceil
        -(-int(duration * 10) // int(MAX_DURATION * 10)),
        1,
    )
    target = len(text) / pieces
    groups: list[list[str]] = [[]]
    size = 0
    for index, word in enumerate(words):
        if groups[-1] and size + len(word) > limit:
            groups.append([])
            size = 0
        groups[-1].append(word)
        size += len(word) + 1
        remaining = len(words) - index - 1
        sentence_end = word.endswith((".", "!", "?", ";", ","))
        if remaining and len(groups) < pieces and (size >= target or (sentence_end and size >= target * 0.6)):
            groups.append([])
            size = 0
    groups = [g for g in groups if g]

    total = sum(len(" ".join(g)) for g in groups) or 1
    cues: list[Cue] = []
    cursor = segment.start
    for group in groups:
        part = " ".join(group)
        length = duration * len(part) / total
        cues.append(Cue(cursor, cursor + length, _balanced_two_lines(part)))
        cursor += length
    cues[-1].end = segment.end
    return cues


def format_cues(segments: list[Cue], glossary: Glossary | None = None) -> list[Cue]:
    """Raw engine segments to subtitle cues.

    Drops invented credits and empty lines, applies the glossary, splits long
    segments, and stretches very short cues into the gap that follows them.
    """
    glossary = glossary or Glossary([], [])
    cues: list[Cue] = []
    for segment in segments:
        text = glossary.apply(" ".join(segment.text.split()))
        if not text or is_empty(text) or is_hallucination(text):
            continue
        if segment.end <= segment.start:
            continue
        cues.extend(_split_segment(Cue(segment.start, segment.end, text)))

    cues.sort(key=lambda c: c.start)
    for index, cue in enumerate(cues):
        next_start = cues[index + 1].start if index + 1 < len(cues) else cue.end + 2
        if cue.end > next_start:
            cue.end = max(cue.start + 0.2, next_start)
        wanted = max(MIN_DURATION, len(cue.text.replace("\n", " ")) / MAX_CPS)
        if cue.end - cue.start < wanted:
            cue.end = min(cue.start + wanted, max(next_start - 0.05, cue.end))
    return cues


def problems(cue: Cue) -> list[str]:
    """Why a cue may need a human look (shown in the review UIs)."""
    flat = cue.text.replace("\n", " ")
    duration = max(cue.end - cue.start, 0.01)
    found = []
    if is_hallucination(flat):
        found.append("possibile testo inventato")
    if any(len(line) > MAX_LINE for line in cue.text.splitlines()) or cue.text.count("\n") >= MAX_LINES:
        found.append("riga troppo lunga")
    if len(flat) / duration > MAX_CPS:
        found.append("troppo veloce da leggere")
    if duration > MAX_DURATION:
        found.append("dura troppo")
    return found
