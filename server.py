#!/usr/bin/env python3
"""Local web server for the clip marker studio.

Serves the static app, streams videos with byte-range support, reads/writes
the clip JSON sidecar stored next to each video, and reads/writes the .srt
subtitles stored next to each rendered clip.
"""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import re
import shutil
import tempfile
import urllib.parse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi"}
STATIC_ROUTES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/styles.css": "styles.css",
    "/app.js": "app.js",
}
SIDECAR_SUFFIX = ".clips.json"
SUBTITLE_SUFFIX = ".srt"
SUBTITLE_BACKUP_SUFFIX = ".orig.srt"
SUBTITLE_META_SUFFIX = ".subs.json"
CLIPS_DIR_NAME = "clips"
SKIP_DIRS = {".git", "__pycache__", "node_modules", "gsubs", "service"}
MAX_CUES = 5000
MAX_CUE_TEXT = 2000
SRT_TIME = re.compile(
    r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
)


def sidecar_path(video: Path) -> Path:
    return video.with_name(video.stem + SIDECAR_SUFFIX)


def subtitle_path(video: Path) -> Path:
    return video.with_name(video.stem + SUBTITLE_SUFFIX)


def subtitle_backup_path(video: Path) -> Path:
    return video.with_name(video.stem + SUBTITLE_BACKUP_SUFFIX)


def subtitle_meta_path(video: Path) -> Path:
    return video.with_name(video.stem + SUBTITLE_META_SUFFIX)


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def within_root(path: Path) -> bool:
    try:
        path.resolve().relative_to(ROOT)
        return True
    except ValueError:
        return False


def resolve_video(value: str) -> Path:
    candidate = Path(urllib.parse.unquote(value))
    if not candidate.is_absolute():
        candidate = ROOT / candidate
    candidate = candidate.resolve()
    if not within_root(candidate):
        raise ValueError("Video path is outside the project directory.")
    if not candidate.is_file():
        raise ValueError("Video file was not found.")
    if not is_video(candidate):
        raise ValueError("Unsupported video file type.")
    return candidate


def relative_to_root(path: Path) -> str:
    return path.resolve().relative_to(ROOT).as_posix()


def read_clips(sidecar: Path) -> list[dict[str, Any]]:
    if not sidecar.is_file():
        return []
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    clips = data.get("clips") if isinstance(data, dict) else data
    return clips if isinstance(clips, list) else []


def discover_videos() -> list[dict[str, Any]]:
    """List source videos and rendered clips (files inside a clips/ folder)."""
    videos: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        in_clips_dir = Path(dirpath).name == CLIPS_DIR_NAME
        if in_clips_dir:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(
                name
                for name in dirnames
                if name not in SKIP_DIRS and not name.startswith(".")
            )
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if not is_video(path):
                continue
            try:
                relative = relative_to_root(path)
                size = path.stat().st_size
            except (OSError, ValueError):
                continue
            clips = read_clips(sidecar_path(path))
            videos.append(
                {
                    "path": relative,
                    "name": path.name,
                    "size": size,
                    "clipCount": len(clips),
                    "kind": "clip" if in_clips_dir else "source",
                    "group": Path(dirpath).parent.name if in_clips_dir else "",
                    "hasSubtitles": subtitle_path(path).is_file(),
                    "reviewed": read_subtitle_meta(path).get("reviewed") is True,
                }
            )
    videos.sort(key=lambda item: (item["kind"] == "clip", item["path"].lower()))
    return videos


def parse_srt_time(hours: str, minutes: str, seconds: str, millis: str) -> float:
    return (
        int(hours) * 3600
        + int(minutes) * 60
        + int(seconds)
        + int(millis.ljust(3, "0")) / 1000
    )


def parse_srt(text: str) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n\s*\n", text):
        lines = block.strip("\n").split("\n")
        for index, line in enumerate(lines):
            match = SRT_TIME.search(line)
            if not match:
                continue
            start = parse_srt_time(*match.group(1, 2, 3, 4))
            end = parse_srt_time(*match.group(5, 6, 7, 8))
            body = "\n".join(part.strip() for part in lines[index + 1 :]).strip()
            if end > start:
                cues.append({"start": round(start, 3), "end": round(end, 3), "text": body})
            break
    cues.sort(key=lambda cue: cue["start"])
    return cues


def read_subtitles(video: Path) -> list[dict[str, Any]]:
    try:
        return parse_srt(subtitle_path(video).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return []


def read_subtitle_meta(video: Path) -> dict[str, Any]:
    meta = subtitle_meta_path(video)
    if not meta.is_file():
        return {}
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def format_timestamp(seconds: float, separator: str) -> str:
    millis = int(round(seconds * 1000))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{millis:03d}"


def cue_lines(text: str) -> list[str]:
    # Blank lines end an SRT/VTT cue, so they are dropped inside the text.
    return [line.strip() for line in text.split("\n") if line.strip()]


def format_srt(cues: list[dict[str, Any]]) -> str:
    blocks = []
    for index, cue in enumerate(cues, start=1):
        timing = (
            f"{format_timestamp(cue['start'], ',')} --> "
            f"{format_timestamp(cue['end'], ',')}"
        )
        blocks.append("\n".join([str(index), timing, *cue_lines(cue["text"])]))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def format_vtt(cues: list[dict[str, Any]]) -> str:
    blocks = ["WEBVTT"]
    for cue in cues:
        timing = (
            f"{format_timestamp(cue['start'], '.')} --> "
            f"{format_timestamp(cue['end'], '.')}"
        )
        text = "\n".join(cue_lines(cue["text"]))
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        blocks.append(timing + ("\n" + text if text else ""))
    return "\n\n".join(blocks) + "\n"


def normalize_cues(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError("The 'cues' field must be an array.")
    if len(raw) > MAX_CUES:
        raise ValueError(f"Too many cues (maximum {MAX_CUES}).")
    cues: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"Cue {index + 1} is not an object.")
        start = item.get("start")
        end = item.get("end")
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, (int, float))
            or not isinstance(end, (int, float))
            or not math.isfinite(start)
            or not math.isfinite(end)
        ):
            raise ValueError(f"Cue {index + 1} has invalid timestamps.")
        if start < 0:
            raise ValueError(f"Cue {index + 1} starts before zero.")
        if end <= start:
            raise ValueError(f"Cue {index + 1} must end after it starts.")
        text = item.get("text")
        if not isinstance(text, str):
            raise ValueError(f"Cue {index + 1} text must be a string.")
        if len(text) > MAX_CUE_TEXT:
            raise ValueError(f"Cue {index + 1} text is too long.")
        text = "\n".join(cue_lines(text))
        if not text:
            continue
        cues.append({"start": round(start, 3), "end": round(end, 3), "text": text})
    cues.sort(key=lambda cue: cue["start"])
    return cues


def write_text_atomic(path: Path, content: str, prefix: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def write_subtitles(
    video: Path, cues: list[dict[str, Any]], reviewed: bool | None
) -> dict[str, Any]:
    srt = subtitle_path(video)
    content = format_srt(cues)
    try:
        current = srt.read_text(encoding="utf-8") if srt.is_file() else None
    except (OSError, UnicodeDecodeError):
        current = None
    # Never create an empty .srt: make_subtitles.py skips clips that have one.
    if content != current and (cues or current is not None):
        backup = subtitle_backup_path(video)
        if srt.is_file() and not backup.exists():
            shutil.copy2(srt, backup)
        write_text_atomic(srt, content, ".subs-")

    meta = read_subtitle_meta(video)
    if reviewed is not None and reviewed != (meta.get("reviewed") is True):
        meta = {
            "reviewed": reviewed,
            "reviewed_at": (
                datetime.now(timezone.utc).isoformat(timespec="seconds")
                if reviewed
                else None
            ),
        }
        write_text_atomic(
            subtitle_meta_path(video),
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            ".subs-",
        )
    return meta


def subtitles_payload(video: Path) -> dict[str, Any]:
    meta = read_subtitle_meta(video)
    return {
        "video": relative_to_root(video),
        "exists": subtitle_path(video).is_file(),
        "hasBackup": subtitle_backup_path(video).is_file(),
        "cues": read_subtitles(video),
        "reviewed": meta.get("reviewed") is True,
        "reviewedAt": meta.get("reviewed_at"),
    }


def normalize_clips(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError("The 'clips' field must be an array.")
    clips: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"Clip {index + 1} is not an object.")
        label = str(item.get("label") or f"clip_{index + 1}").strip()
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Clip {index + 1} has invalid timestamps.") from error
        if not math.isfinite(start) or not math.isfinite(end):
            raise ValueError(f"Clip {index + 1} has invalid timestamps.")
        if start < 0:
            raise ValueError(f"Clip {index + 1} starts before zero.")
        if end <= start:
            raise ValueError(f"Clip {index + 1} must end after it starts.")
        clips.append(
            {
                "label": label or f"clip_{index + 1}",
                "start": round(start, 3),
                "end": round(end, 3),
            }
        )
    return clips


def write_clips(sidecar: Path, video: Path, clips: list[dict[str, Any]]) -> None:
    payload = {"video": relative_to_root(video), "clips": clips}
    write_text_atomic(
        sidecar,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        ".clips-",
    )


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    if not header or not header.lower().startswith("bytes="):
        return None
    spec = header[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_text, end_text = spec.split("-", 1)
    try:
        if not start_text:
            suffix = int(end_text)
            if suffix <= 0:
                return None
            start = max(0, size - suffix)
            end = size - 1
        else:
            start = int(start_text)
            end = int(end_text) if end_text else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return None
    return start, min(end, size - 1)


class ClipHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ClipStudio/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        print(f"{self.address_string()} - {format % args}")

    def send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status: int, message: str) -> None:
        self.send_json({"error": message}, status)

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path.startswith("/media/"):
            self.serve_media(path[len("/media/") :], head_only=True)
            return
        static_name = STATIC_ROUTES.get(path)
        if static_name:
            self.serve_static(static_name, head_only=True)
            return
        self.send_error_json(HTTPStatus.NOT_FOUND, "Not found.")

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)

        if path == "/api/videos":
            self.send_json({"videos": discover_videos()})
            return

        if path == "/api/clips":
            self.handle_get_clips(parsed.query)
            return

        if path == "/api/subtitles":
            self.handle_get_subtitles(parsed.query)
            return

        if path == "/api/subtitles.vtt":
            self.handle_get_vtt(parsed.query)
            return

        if path.startswith("/media/"):
            self.serve_media(path[len("/media/") :])
            return

        if path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        static_name = STATIC_ROUTES.get(path)
        if static_name:
            self.serve_static(static_name)
            return

        self.send_error_json(HTTPStatus.NOT_FOUND, "Not found.")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/clips":
            self.handle_post_clips(parsed.query)
            return
        if parsed.path == "/api/subtitles":
            self.handle_post_subtitles(parsed.query)
            return
        self.send_error_json(HTTPStatus.NOT_FOUND, "Not found.")

    def video_from_query(self, query: str) -> Path | None:
        params = urllib.parse.parse_qs(query)
        video_value = (params.get("video") or [""])[0]
        try:
            return resolve_video(video_value)
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return None

    def read_json_body(self) -> tuple[bool, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 5_000_000:
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Invalid request body.")
            return False, None

        try:
            return True, json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Invalid JSON.")
            return False, None

    def handle_get_clips(self, query: str) -> None:
        video = self.video_from_query(query)
        if video is None:
            return
        clips = read_clips(sidecar_path(video))
        self.send_json({"video": relative_to_root(video), "clips": clips})

    def handle_post_clips(self, query: str) -> None:
        video = self.video_from_query(query)
        if video is None:
            return

        ok, payload = self.read_json_body()
        if not ok:
            return

        try:
            clips = normalize_clips(payload.get("clips") if isinstance(payload, dict) else None)
            write_clips(sidecar_path(video), video, clips)
        except (ValueError, OSError) as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return

        self.send_json(
            {
                "video": relative_to_root(video),
                "clips": clips,
                "sidecar": relative_to_root(sidecar_path(video)),
            }
        )

    def handle_get_subtitles(self, query: str) -> None:
        video = self.video_from_query(query)
        if video is None:
            return
        self.send_json(subtitles_payload(video))

    def handle_get_vtt(self, query: str) -> None:
        video = self.video_from_query(query)
        if video is None:
            return
        if not subtitle_path(video).is_file():
            self.send_error_json(HTTPStatus.NOT_FOUND, "Subtitles not found.")
            return
        body = format_vtt(read_subtitles(video)).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/vtt; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def handle_post_subtitles(self, query: str) -> None:
        video = self.video_from_query(query)
        if video is None:
            return

        ok, payload = self.read_json_body()
        if not ok:
            return
        if not isinstance(payload, dict):
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Expected a JSON object.")
            return

        reviewed = payload.get("reviewed")
        try:
            cues = normalize_cues(payload.get("cues"))
            write_subtitles(video, cues, reviewed if isinstance(reviewed, bool) else None)
        except (ValueError, OSError) as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return

        self.send_json(subtitles_payload(video))

    def serve_static(self, name: str, head_only: bool = False) -> None:
        path = ROOT / name
        try:
            body = path.read_bytes()
        except OSError:
            self.send_error_json(HTTPStatus.NOT_FOUND, "Not found.")
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {
            "application/javascript",
            "application/json",
        }:
            content_type += "; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def serve_media(self, relative: str, head_only: bool = False) -> None:
        candidate = Path(relative)
        path = (ROOT / candidate).resolve()
        if not within_root(path) or not path.is_file() or not is_video(path):
            self.send_error_json(HTTPStatus.NOT_FOUND, "Video not found.")
            return

        try:
            size = path.stat().st_size
        except OSError:
            self.send_error_json(HTTPStatus.NOT_FOUND, "Video not found.")
            return

        byte_range = parse_range(self.headers.get("Range"), size)
        if self.headers.get("Range") and byte_range is None:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if byte_range is None:
            start, end = 0, size - 1
            status = HTTPStatus.OK
        else:
            start, end = byte_range
            status = HTTPStatus.PARTIAL_CONTENT

        length = end - start + 1
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()

        if head_only:
            return

        try:
            with path.open("rb") as stream:
                stream.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = stream.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the clip marker studio.")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on.")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind to.")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), ClipHandler)
    print(f"Clip Marker Studio running at http://{args.host}:{args.port}/")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
