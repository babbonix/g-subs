#!/usr/bin/env python3
"""Render video clips from the marker JSON created by the clip studio.

Usage:
    python3 make_clips.py                  # every video that has a clips JSON
    python3 make_clips.py movies/foo.mp4   # one specific video
    python3 make_clips.py --dry-run        # show ffmpeg commands only

Clip definitions are read from <video>.clips.json next to each video, and the
finished MP4 files are written to the video's folder under clips/. Existing
clip files are skipped unless --overwrite is passed.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi"}
SIDECAR_SUFFIX = ".clips.json"
SKIP_DIRS = {".git", "clips", "__pycache__", "node_modules"}


def sidecar_path(video: Path) -> Path:
    return video.with_name(video.stem + SIDECAR_SUFFIX)


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def find_videos_with_clips() -> list[Path]:
    found: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or not is_video(path):
            continue
        if any(part in SKIP_DIRS or part.startswith(".") for part in path.relative_to(ROOT).parts):
            continue
        if sidecar_path(path).is_file():
            found.append(path)
    return sorted(found, key=lambda item: str(item).lower())


def load_clips(video: Path) -> list[Any]:
    sidecar = sidecar_path(video)
    if not sidecar.is_file():
        raise FileNotFoundError(f"No clip JSON found for {video}.")
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    clips = data.get("clips") if isinstance(data, dict) else data
    if not isinstance(clips, list):
        raise ValueError(f"{sidecar.name} does not contain a clips array.")
    return clips


def probe_duration(video: Path) -> float | None:
    if not shutil.which("ffprobe"):
        return None
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(video),
    ]
    try:
        result = subprocess.run(
            command, check=True, capture_output=True, text=True
        )
        return float(result.stdout.strip())
    except (subprocess.CalledProcessError, ValueError):
        return None


def sanitize_label(label: str, index: int) -> str:
    cleaned = re.sub(r"[^\w\-. ]+", "", label, flags=re.UNICODE).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = cleaned.strip("._-")
    if not cleaned:
        cleaned = f"clip_{index + 1}"
    return cleaned[:100]


def unique_name(name: str, used: set[str]) -> str:
    candidate = name
    counter = 2
    while candidate.lower() in used:
        candidate = f"{name}-{counter}"
        counter += 1
    used.add(candidate.lower())
    return candidate


def clips_dir(video: Path) -> Path:
    return video.parent / video.stem / "clips"


def plan_clips(clips: list[Any], duration: float | None) -> list[dict[str, Any]]:
    """Each clip definition with its clamped range and output file name.

    Shared with make_subtitles.py, which slices a whole-film transcript into
    the same file names.
    """
    used_names: set[str] = set()
    plan: list[dict[str, Any]] = []
    for index, clip in enumerate(clips):
        item: dict[str, Any] = {"index": index, "label": f"clip {index + 1}", "error": None}
        plan.append(item)
        if not isinstance(clip, dict):
            item["error"] = "not an object"
            continue
        label = str(clip.get("label") or f"clip_{index + 1}").strip()
        item["label"] = label
        try:
            start = float(clip["start"])
            end = float(clip["end"])
        except (KeyError, TypeError, ValueError):
            item["error"] = "invalid timestamps"
            continue
        if not math.isfinite(start) or not math.isfinite(end):
            item["error"] = "invalid timestamps"
            continue
        start = max(0.0, start)
        if duration is not None:
            start = min(start, duration)
            end = min(end, duration)
        if end - start < 0.05:
            item["error"] = "clip is empty"
            continue
        item.update(start=start, end=end, filename=unique_name(sanitize_label(label, index), used_names) + ".mp4")
    return plan


def render_clip(
    video: Path,
    output: Path,
    start: float,
    end: float,
    args: argparse.Namespace,
) -> None:
    duration = end - start
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(video),
        "-t",
        f"{duration:.3f}",
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-sn",
        "-dn",
        "-c:v",
        "libx264",
        "-preset",
        args.preset,
        "-crf",
        str(args.crf),
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(output),
    ]

    if args.dry_run:
        print("  " + shlex.join(command))
        return

    subprocess.run(command, check=True)


def process_video(video: Path, args: argparse.Namespace) -> int:
    try:
        clips = load_clips(video)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"! {video}: {error}", file=sys.stderr)
        return 0

    if not clips:
        print(f"- {video}: no clips defined, skipping.")
        return 0

    duration = probe_duration(video)
<<<<<<< Updated upstream
    output_dir = clips_dir(video)
=======
    output_dir = video.parent / "clips"
>>>>>>> Stashed changes
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n{video}")
    print(f"  {len(clips)} clip(s) → {output_dir}")
    if duration:
        print(f"  source duration {duration:.3f}s")

    rendered = 0
    skipped = 0

    for item in plan_clips(clips, duration):
        index, label = item["index"], item["label"]
        if item["error"]:
            print(f"  ! {label}: {item['error']}, skipping.", file=sys.stderr)
            skipped += 1
            continue
        start, end, filename = item["start"], item["end"], item["filename"]
        output = output_dir / filename

        if output.exists() and not args.overwrite:
            print(f"  - {label}: {filename} already exists, skipping.")
            skipped += 1
            continue

        print(
            f"  [{index + 1}/{len(clips)}] {label}: "
            f"{start:.3f} → {end:.3f} ({end - start:.3f}s) → {filename}"
        )
        try:
            render_clip(video, output, start, end, args)
            rendered += 1
        except FileNotFoundError:
            print("! ffmpeg was not found on PATH.", file=sys.stderr)
            return rendered
        except subprocess.CalledProcessError as error:
            print(f"  ! ffmpeg failed with exit code {error.returncode}.", file=sys.stderr)
            skipped += 1

    print(f"  done: {rendered} rendered, {skipped} skipped.")
    return rendered


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render clips defined by the clip marker JSON files."
    )
    parser.add_argument(
        "videos",
        nargs="*",
        help="Video files to process (default: all videos with a clips JSON).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the ffmpeg commands without rendering anything.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-render clips even when the output file already exists.",
    )
    parser.add_argument(
        "--crf",
        type=int,
        default=20,
        help="H.264 quality (lower is better, default: 20).",
    )
    parser.add_argument(
        "--preset",
        default="veryfast",
        help="x264 encoding preset (default: veryfast).",
    )
    args = parser.parse_args()

    if args.videos:
        videos = []
        for value in args.videos:
            path = Path(value)
            if not path.is_absolute():
                path = (Path.cwd() / path).resolve()
            if not path.is_file():
                parser.error(f"Video not found: {value}")
            videos.append(path)
    else:
        videos = find_videos_with_clips()

    if not videos:
        print("No videos with clip JSON found. Create some clips in the studio first.")
        return

    if not args.dry_run and not shutil.which("ffmpeg"):
        print("ffmpeg was not found on PATH.", file=sys.stderr)
        sys.exit(1)

    total = 0
    for video in videos:
        total += process_video(video, args)

    print(f"\nFinished. {total} clip(s) written." if not args.dry_run else "\nDry run complete.")


if __name__ == "__main__":
    main()
