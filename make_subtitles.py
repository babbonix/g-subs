#!/usr/bin/env python3
"""Write Greek subtitles (.srt) for rendered clips, or for whole films.

Engines, best first (see the benchmark in README.md):

  remote          the transcription service on the mini PC (GSUBS_URL + GSUBS_TOKEN):
                  whisper.cpp large-v3 on its GPU, nothing to install here
  whisper-cpp     whisper.cpp on this machine (brew install whisper-cpp; Metal on a Mac)
  faster-whisper  pip install faster-whisper; CPU int8, slower, same quality
  openai-whisper  the original CLI; slowest and least accurate, kept for comparison

`auto` (the default) picks the first one that is set up.

Usage:
    python3 make_subtitles.py                               # every clips/ folder
    python3 make_subtitles.py movies/GR_zootopia-2/clips
    python3 make_subtitles.py movies/GR_zootopia-2/GR_zootopia-2.mp4   # the whole film
    python3 make_subtitles.py --slice                       # cut film .srt files into per-clip .srt
    python3 make_subtitles.py --engine remote --preset veloce

A glossary of names (glossary.txt next to the film, or <film>.glossary.txt)
is fed to the model and used to fix spellings; see README.md.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from gsubs.audio import extract_audio  # noqa: E402
from gsubs.cleanup import Glossary, format_cues  # noqa: E402
from gsubs.engines import DEFAULT_PRESET, PRESETS, WhisperCpp, find_whisper_cli, model_path  # noqa: E402
from gsubs.pipeline import transcribe_audio  # noqa: E402
from gsubs.srt import read_srt, slice_cues, write_srt  # noqa: E402

VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi"}
AUDIO_EXTENSIONS = {".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus"}
SKIP_DIRS = {".git", "__pycache__", "node_modules", "gsubs", "service"}
CLIPS_DIR_NAME = "clips"
MODELS_DIR = Path(os.environ.get("GSUBS_MODELS", Path.home() / ".cache" / "g-subs"))


def is_media(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS | AUDIO_EXTENSIONS and not path.name.startswith(".")


def find_default_clip_dirs() -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(ROOT):
        dirnames[:] = sorted(n for n in dirnames if n not in SKIP_DIRS and not n.startswith("."))
        directory = Path(dirpath)
        if directory.name == CLIPS_DIR_NAME:
            found.append(directory)
            dirnames[:] = []
    return found


def collect(paths: list[str]) -> list[Path]:
    items: list[Path] = []
    if not paths:
        for directory in find_default_clip_dirs():
            items.extend(sorted(c for c in directory.iterdir() if is_media(c)))
    for value in paths:
        path = Path(value)
        path = path if path.is_absolute() else (Path.cwd() / path).resolve()
        if path.is_dir():
            items.extend(sorted(c for c in path.rglob("*") if is_media(c) and CLIPS_DIR_NAME in c.parts or c.parent == path and is_media(c)))
        elif is_media(path):
            items.append(path)
        else:
            print(f"! Not a video or audio file, or a directory: {value}", file=sys.stderr)
    return list(dict.fromkeys(p.resolve() for p in items))


def subtitle_path(media: Path) -> Path:
    return media.with_suffix(".srt")


def glossary_for(media: Path) -> Glossary:
    """<film>.glossary.txt, or glossary.txt in the media folder or any parent up to the project root."""
    candidates = [media.with_suffix(".glossary.txt")]
    # A clip lives in <film folder>/<film>/clips/: the film's glossary sits next to the film.
    if media.parent.name == CLIPS_DIR_NAME:
        film_dir = media.parent.parent
        candidates.append(film_dir.parent / f"{film_dir.name}.glossary.txt")
    folder = media.parent
    while True:
        candidates.append(folder / "glossary.txt")
        if folder == ROOT or folder.parent == folder:
            break
        folder = folder.parent
    for candidate in candidates:
        if candidate.is_file():
            return Glossary.load(candidate)
    return Glossary([], [])


# --- engines -------------------------------------------------------------------


def pick_engine(name: str) -> str:
    if name != "auto":
        return name
    if os.environ.get("GSUBS_URL") and os.environ.get("GSUBS_TOKEN"):
        return "remote"
    if find_whisper_cli():
        return "whisper-cpp"
    try:
        import faster_whisper  # noqa: F401

        return "faster-whisper"
    except ImportError:
        pass
    return "openai-whisper"


def run_local(items: list[Path], args: argparse.Namespace) -> tuple[int, int]:
    preset = PRESETS[args.preset]
    if args.engine == "whisper-cpp":
        cli = find_whisper_cli(args.whisper_cpp)
        if not cli:
            sys.exit("! whisper-cli not found. On a Mac: brew install whisper-cpp. Or use --engine remote.")
        model = model_path(args.model or preset.model, MODELS_DIR)
    written = failed = 0
    for media in items:
        print(f"\n{media.relative_to(ROOT) if media.is_relative_to(ROOT) else media}")
        glossary = glossary_for(media)
        try:
            if args.engine == "whisper-cpp":
                engine = WhisperCpp(cli, model, preset, args.language, glossary.prompt())
            else:
                from gsubs.engines import FasterWhisper

                engine = FasterWhisper(args.model or "large-v3", args.language, glossary.prompt(), args.threads)
            with tempfile.TemporaryDirectory(prefix="gsubs-") as tmp:
                audio = Path(tmp) / "audio.flac"
                extract_audio(media, audio)
                started = time.monotonic()
                cues, stats = transcribe_audio(
                    audio, engine, Path(tmp) / "work", glossary,
                    lambda f, note: print(f"  {f * 100:5.1f}%  {note}", end="\r", flush=True),
                )
            write_srt(subtitle_path(media), cues)
            took = time.monotonic() - started
            print(f"  saved {subtitle_path(media).name}: {len(cues)} lines, "
                  f"{stats['duration']:.0f} s of audio in {took:.0f} s" + (f", {stats['retried']} guarded" if stats["retried"] else ""))
            written += 1
        except (RuntimeError, subprocess.CalledProcessError, OSError) as error:
            print(f"  ! {error}", file=sys.stderr)
            failed += 1
    return written, failed


def run_openai_whisper(items: list[Path], args: argparse.Namespace) -> tuple[int, int]:
    """The original CLI, kept for comparison. Its output still goes through the guard and formatter."""
    cli = args.whisper or os.environ.get("WHISPER_CLI") or shutil.which("whisper") or str(Path.home() / "whisper/venv/bin/whisper")
    if not shutil.which(cli) and not Path(cli).is_file():
        sys.exit("! openai-whisper CLI not found: pip install -U openai-whisper, or use another --engine.")
    written = failed = 0
    for media in items:
        with tempfile.TemporaryDirectory(prefix="gsubs-") as tmp:
            command = [cli, "--model", args.model or "medium", "--language", args.language, "--task", "transcribe",
                       "--output_dir", tmp, "--output_format", "srt", "--condition_on_previous_text", "False", str(media)]
            glossary = glossary_for(media)
            if glossary.prompt():
                command[1:1] = ["--initial_prompt", glossary.prompt()]
            try:
                subprocess.run(command, check=True)
                raw = read_srt(Path(tmp) / (media.stem + ".srt"))
                write_srt(subtitle_path(media), format_cues(raw, glossary))
                print(f"  saved {subtitle_path(media).name}")
                written += 1
            except (subprocess.CalledProcessError, OSError) as error:
                print(f"  ! {error}", file=sys.stderr)
                failed += 1
    return written, failed


class Remote:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    def call(self, method: str, path: str, body: bytes | dict | None = None, raw: bool = False):
        headers = {"Authorization": f"Bearer {self.token}", "User-Agent": "g-subs-cli"}
        data = None
        if isinstance(body, dict):
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = body
            headers["Content-Type"] = "application/octet-stream"
        request = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        for attempt in range(6):
            try:
                with urllib.request.urlopen(request, timeout=300) as response:
                    payload = response.read()
                    return payload.decode("utf-8") if raw else json.loads(payload or b"null")
            except urllib.error.HTTPError as error:
                message = error.read().decode("utf-8", "replace")
                try:
                    message = json.loads(message).get("error", message)
                except ValueError:
                    pass
                if error.code < 500:
                    raise RuntimeError(f"{error.code}: {message}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                pass
            time.sleep(2 ** attempt)
        raise RuntimeError(f"the service at {self.url} does not answer")

    def submit(self, audio: Path, name: str, args: argparse.Namespace, glossary_text: str) -> str:
        size = audio.stat().st_size
        job = self.call("POST", "/api/jobs", {"name": name, "size": size, "language": args.language,
                                              "preset": args.preset, "glossary": glossary_text})
        chunk = job["chunk_bytes"]
        with open(audio, "rb") as handle:
            offset = 0
            while offset < size:
                handle.seek(offset)
                result = self.call("PUT", f"/api/jobs/{job['id']}/upload?offset={offset}", handle.read(chunk))
                offset = result["received"]
        self.call("POST", f"/api/jobs/{job['id']}/complete")
        return job["id"]


def run_remote(items: list[Path], args: argparse.Namespace) -> tuple[int, int]:
    url, token = os.environ.get("GSUBS_URL"), os.environ.get("GSUBS_TOKEN")
    if not url or not token:
        sys.exit("! Set GSUBS_URL and GSUBS_TOKEN (make a token on the service's page).")
    remote = Remote(url, token)
    pending: dict[str, Path] = {}
    failed = 0
    # Send only the audio: a 10 MB clip becomes about 0.5 MB, a film about 60 MB an hour.
    for media in items:
        print(f"  uploading {media.name}...", flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix="gsubs-") as tmp:
                audio = Path(tmp) / "audio.flac"
                extract_audio(media, audio)
                glossary_file = next((p for p in [media.with_suffix(".glossary.txt")] if p.is_file()), None)
                text = glossary_file.read_text(encoding="utf-8") if glossary_file else _glossary_text(media)
                pending[remote.submit(audio, media.name, args, text)] = media
        except (RuntimeError, subprocess.CalledProcessError, OSError) as error:
            print(f"  ! {media.name}: {error}", file=sys.stderr)
            failed += 1

    written = 0
    last = ""
    while pending:
        time.sleep(5)
        for job_id, media in list(pending.items()):
            try:
                job = remote.call("GET", f"/api/jobs/{job_id}")
            except RuntimeError as error:
                print(f"\n  ! {media.name}: {error}", file=sys.stderr)
                continue
            if job["status"] == "done":
                text = remote.call("GET", f"/api/jobs/{job_id}/subtitles?format=srt", raw=True)
                subtitle_path(media).write_text(text, encoding="utf-8")
                print(f"\n  saved {subtitle_path(media).relative_to(ROOT) if subtitle_path(media).is_relative_to(ROOT) else subtitle_path(media)}")
                written += 1
                del pending[job_id]
            elif job["status"] in ("failed", "canceled"):
                print(f"\n  ! {media.name}: {job.get('error') or job['status']}", file=sys.stderr)
                failed += 1
                del pending[job_id]
        line = ", ".join(f"{m.stem} {remote_progress(remote, j)}" for j, m in list(pending.items())[:3])
        if pending and line != last:
            print(f"  waiting: {line}" + (" …" if len(pending) > 3 else ""), end="\r", flush=True)
            last = line
    return written, failed


def remote_progress(remote: Remote, job_id: str) -> str:
    try:
        job = remote.call("GET", f"/api/jobs/{job_id}")
    except RuntimeError:
        return "?"
    if job["status"] == "transcribing":
        return f"{job['progress'] * 100:.0f}%"
    return job["status"]


def _glossary_text(media: Path) -> str:
    glossary = glossary_for(media)
    return "\n".join(glossary.terms)


# --- slicing a film transcript into clips -----------------------------------


def slice_films(args: argparse.Namespace) -> None:
    """For every film with clips and a film-level .srt, write each clip's .srt from it.

    Transcribing the film once is faster than transcribing each clip, gives the
    model the full context, and never cuts a sentence at a clip's edge.
    """
    from make_clips import clips_dir, find_videos_with_clips, load_clips, plan_clips, probe_duration

    films = find_videos_with_clips()
    if not films:
        print("No films with clips found.")
        return
    for film in films:
        srt = subtitle_path(film)
        if not srt.is_file():
            print(f"- {film.name}: no {srt.name} yet. Transcribe the film first: "
                  f"python3 make_subtitles.py {shlex.quote(str(film.relative_to(ROOT)))}")
            continue
        cues = read_srt(srt)
        out_dir = clips_dir(film)
        made = 0
        for item in plan_clips(load_clips(film), probe_duration(film)):
            if item["error"]:
                continue
            target = subtitle_path(out_dir / item["filename"])
            if target.exists() and not args.overwrite:
                continue
            write_srt(target, slice_cues(cues, item["start"], item["end"]))
            made += 1
        print(f"- {film.name}: {made} clip subtitle(s) written to {out_dir.relative_to(ROOT)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Write Greek subtitles for clips or films.")
    parser.add_argument("paths", nargs="*", help="Clips, films, or folders (default: every clips/ folder).")
    parser.add_argument("--engine", default="auto", choices=["auto", "remote", "whisper-cpp", "faster-whisper", "openai-whisper"])
    parser.add_argument("--preset", default=DEFAULT_PRESET, choices=sorted(PRESETS), help="qualita (large-v3) or veloce (turbo).")
    parser.add_argument("--model", default=None, help="Override the model (ggml name for whisper-cpp, e.g. large-v3-q5_0).")
    parser.add_argument("--language", default="el", help="Language code (default: el).")
    parser.add_argument("--threads", type=int, default=8, help="CPU threads for faster-whisper.")
    parser.add_argument("--whisper-cpp", default=None, help="Path to whisper-cli.")
    parser.add_argument("--whisper", default=None, help="Path to the openai-whisper CLI.")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing .srt files.")
    parser.add_argument("--slice", action="store_true", help="Cut film .srt files into per-clip .srt files and exit.")
    parser.add_argument("--dry-run", action="store_true", help="List what would be transcribed.")
    args = parser.parse_args()

    if args.slice:
        slice_films(args)
        return

    if not shutil.which("ffmpeg"):
        sys.exit("! ffmpeg was not found on PATH.")

    items = collect(args.paths)
    if not items:
        print("No clips found. Render clips first with python3 make_clips.py.")
        return
    todo = [m for m in items if args.overwrite or not (subtitle_path(m).is_file() and subtitle_path(m).stat().st_size)]
    skipped = len(items) - len(todo)
    if skipped:
        print(f"{skipped} file(s) already have subtitles (use --overwrite to redo them).")
    if not todo:
        return

    args.engine = pick_engine(args.engine)
    print(f"{len(todo)} file(s) to transcribe with {args.engine}, preset {args.preset}.")
    if args.dry_run:
        for media in todo:
            print(f"  {media}")
        return

    try:
        if args.engine == "remote":
            written, failed = run_remote(todo, args)
        elif args.engine == "openai-whisper":
            written, failed = run_openai_whisper(todo, args)
        else:
            written, failed = run_local(todo, args)
    except KeyboardInterrupt:
        print("\nInterrupted. Finished subtitles were kept; run again to continue.")
        sys.exit(130)
    print(f"\nDone. {written} written, {skipped} already existed, {failed} failed.")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
