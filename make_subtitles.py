#!/usr/bin/env python3
"""Transcribe Greek dialogue in rendered clips using the OpenAI Whisper CLI.

By default this scans every "clips" directory in the project, uses the medium
model with Greek language detection disabled (language="el"), and writes a
<clip>.srt subtitle next to each clip that does not already have one. Nothing
is burned into the video, so VLC can load the subtitle automatically.

Usage:
    python3 make_subtitles.py
    python3 make_subtitles.py movies/GR_zootopia-2/clips
    python3 make_subtitles.py --model large-v3

Requires the OpenAI Whisper CLI (pip install -U openai-whisper) and ffmpeg.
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


def is_video(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS


def resolve_whisper(value: str | None) -> str | None:
    if value:
        path = Path(value).expanduser()
        if path.is_file():
            return str(path)
        return shutil.which(value) or value

    environment = os.environ.get("WHISPER_CLI")
    if environment:
        return environment

    found = shutil.which("whisper")
    if found:
        return found

    venv_cli = Path.home() / "whisper" / "venv" / "bin" / "whisper"
    if venv_cli.is_file():
        return str(venv_cli)

    return None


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


def subtitle_path(clip: Path) -> Path:
    return clip.with_suffix(".srt")


def has_subtitle(clip: Path) -> bool:
    target = subtitle_path(clip)
    try:
        return target.is_file() and target.stat().st_size > 0
    except OSError:
        return False


def whisper_command(
    clips: list[Path], output_dir: Path, args: argparse.Namespace
) -> list[str]:
    command = [
        args.whisper,
        "--model",
        args.model,
        "--language",
        args.language,
        "--task",
        "transcribe",
        "--output_dir",
        str(output_dir),
        "--output_format",
        "srt",
    ]
    if args.device:
        command.extend(["--device", args.device])
    command.extend(str(clip) for clip in clips)
    return command


def transcribe_group(
    clips: list[Path], args: argparse.Namespace
) -> tuple[int, int]:
    directory = clips[0].parent
    print(f"\n{directory}")
    print(f"  {len(clips)} clip(s) to transcribe with model '{args.model}'.")
    print("  Whisper writes each .srt as soon as that clip finishes.")

    command = whisper_command(clips, directory, args)

    if args.dry_run:
        print("  " + shlex.join(command))
        return 0, 0

    interrupted = False
    try:
        subprocess.run(command, check=True)
    except FileNotFoundError:
        print("! Whisper CLI was not found on PATH.", file=sys.stderr)
        return 0, len(clips)
    except KeyboardInterrupt:
        interrupted = True
    except subprocess.CalledProcessError as error:
        print(
            f"! Whisper failed with exit code {error.returncode}.",
            file=sys.stderr,
        )

    written = 0
    failed = 0
    for clip in clips:
        target = subtitle_path(clip)
        if has_subtitle(clip):
            print(f"  saved {target}")
            written += 1
        else:
            if not interrupted:
                print(
                    f"  ! no subtitle was produced for {clip.name}",
                    file=sys.stderr,
                )
            failed += 1

    if interrupted:
        raise KeyboardInterrupt
    return written, failed


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Transcribe Greek dialogue in clips to SRT subtitles."
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Clip files or directories (default: every clips/ folder in the project).",
    )
    parser.add_argument(
        "--model",
        default="medium",
        help="Whisper model name or path (default: medium).",
    )
    parser.add_argument(
        "--language",
        default="el",
        help="Whisper language code (default: el, modern Greek).",
    )
    parser.add_argument(
        "--device",
        default=None,
        help="Whisper device, e.g. cpu or cuda (default: Whisper's choice).",
    )
    parser.add_argument(
        "--whisper",
        default=None,
        help="Whisper CLI executable (default: auto-detect PATH or ~/whisper/venv).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print commands without transcribing anything.",
    )
    args = parser.parse_args()

    resolved_whisper = resolve_whisper(args.whisper)
    args.whisper = resolved_whisper or "whisper"

    clips = collect_clips(args.paths)
    if not clips:
        print(
            "No clip videos found. Render clips first with python3 make_clips.py."
        )
        return

    missing: list[Path] = []
    skipped = 0
    for clip in clips:
        if has_subtitle(clip):
            print(f"- {clip}: subtitle already exists, skipping.")
            skipped += 1
        else:
            missing.append(clip)

    if not missing:
        print(f"\nDone. All {skipped} clip(s) already have subtitles.")
        return

    if not args.dry_run and not shutil.which(args.whisper):
        print(
            f"! Whisper CLI '{args.whisper}' was not found.\n"
            "  Activate the venv or pass --whisper ~/whisper/venv/bin/whisper.\n"
            "  Install it with: pip install -U openai-whisper",
            file=sys.stderr,
        )
        sys.exit(1)

    if not args.dry_run and not shutil.which("ffmpeg"):
        print("! ffmpeg was not found on PATH.", file=sys.stderr)
        sys.exit(1)

    groups: dict[Path, list[Path]] = {}
    for clip in missing:
        groups.setdefault(clip.parent, []).append(clip)

    written = 0
    failed = 0
    try:
        for directory in sorted(groups, key=lambda item: str(item).lower()):
            group_written, group_failed = transcribe_group(groups[directory], args)
            written += group_written
            failed += group_failed
    except KeyboardInterrupt:
        print(
            "\nInterrupted. Subtitles completed before the stop were kept; "
            "run the script again to continue."
        )
        sys.exit(130)

    if args.dry_run:
        print("\nDry run complete.")
    else:
        print(
            f"\nDone. {written} subtitle(s) written, "
            f"{skipped} already existed, {failed} failed."
        )
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
