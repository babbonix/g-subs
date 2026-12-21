#!/usr/bin/env python3
"""Extract audio from rendered clips into WAV files next to each clip.

By default this scans every "clips" directory in the project. Each clip gets a
<clip>.wav audio file in the same directory; clips that already have a
non-empty audio file are skipped.

Usage:
    python3 make_audio.py
    python3 make_audio.py movies/GR_zootopia-2/clips
    python3 make_audio.py --dry-run

Requires ffmpeg on PATH.
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi"}
SKIP_DIRS = {".git", "__pycache__", "node_modules"}
CLIPS_DIR_NAME = "clips"
AUDIO_SUFFIX = ".wav"


def is_video(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS


def find_default_clip_dirs() -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(ROOT):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in SKIP_DIRS and not name.startswith(".")
        )
        directory = Path(dirpath)
        if directory.name == CLIPS_DIR_NAME:
            found.append(directory)
            dirnames[:] = []
    return found


def collect_clips(paths: list[str]) -> list[Path]:
    if not paths:
        clips: list[Path] = []
        for directory in find_default_clip_dirs():
            clips.extend(
                sorted(
                    child
                    for child in directory.iterdir()
                    if is_video(child) and not child.name.startswith(".")
                )
            )
        return deduplicate(clips)

    clips = []
    for value in paths:
        path = Path(value)
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        if path.is_dir():
            clips.extend(
                sorted(
                    child
                    for child in path.rglob("*")
                    if is_video(child) and not child.name.startswith(".")
                )
            )
        elif is_video(path):
            clips.append(path)
        else:
            print(f"! Not a video file or directory: {value}", file=sys.stderr)
    return deduplicate(clips)


def deduplicate(items: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    unique: list[Path] = []
    for item in items:
        key = item.resolve()
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def audio_path(clip: Path) -> Path:
    return clip.with_suffix(AUDIO_SUFFIX)


def has_audio(clip: Path) -> bool:
    target = audio_path(clip)
    try:
        return target.is_file() and target.stat().st_size > 0
    except OSError:
        return False


def extract_command(clip: Path, output: Path) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(clip),
        "-vn",
        "-map",
        "0:a:0",
        "-c:a",
        "pcm_s16le",
        str(output),
    ]


def extract_audio(clip: Path, args: argparse.Namespace) -> bool:
    output = audio_path(clip)
    command = extract_command(clip, output)

    if args.dry_run:
        print("  " + shlex.join(command))
        return True

    try:
        subprocess.run(command, check=True)
    except FileNotFoundError:
        print("! ffmpeg was not found on PATH.", file=sys.stderr)
        sys.exit(1)
    except subprocess.CalledProcessError as error:
        print(
            f"  ! ffmpeg failed for {clip.name} with exit code {error.returncode}.",
            file=sys.stderr,
        )
        try:
            output.unlink()
        except OSError:
            pass
        return False

    if not has_audio(clip):
        print(f"  ! no audio was produced for {clip.name}.", file=sys.stderr)
        return False
    return True


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract WAV audio from rendered clips."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Clip files or directories (default: every clips/ folder in the project).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print ffmpeg commands without extracting anything.",
    )
    args = parser.parse_args()

    clips = collect_clips(args.paths)
    if not clips:
        print("No clip videos found. Render clips first with python3 make_clips.py.")
        return

    if not args.dry_run and not shutil.which("ffmpeg"):
        print("ffmpeg was not found on PATH.", file=sys.stderr)
        sys.exit(1)

    extracted = 0
    skipped = 0
    failed = 0

    for clip in clips:
        if has_audio(clip):
            print(f"- {clip}: audio already exists, skipping.")
            skipped += 1
            continue
        print(f"  {clip.name} → {audio_path(clip).name}")
        if extract_audio(clip, args):
            extracted += 1
        else:
            failed += 1

    if args.dry_run:
        print("\nDry run complete.")
    else:
        print(
            f"\nDone. {extracted} audio file(s) extracted, "
            f"{skipped} already existed, {failed} failed."
        )
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
