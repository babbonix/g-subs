#!/usr/bin/env python3
"""Local web server for the clip marker studio.

Serves the static app, streams videos with byte-range support, and reads/writes
the clip JSON sidecar stored next to each video.
"""

from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import tempfile
import urllib.parse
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
SKIP_DIRS = {".git", "clips", "__pycache__", "node_modules"}


def sidecar_path(video: Path) -> Path:
    return video.with_name(video.stem + SIDECAR_SUFFIX)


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
    videos: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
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
                }
            )
    videos.sort(key=lambda item: item["path"].lower())
    return videos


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
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    payload = {"video": relative_to_root(video), "clips": clips}
    handle, temporary = tempfile.mkstemp(
        prefix=".clips-", suffix=".tmp", dir=sidecar.parent
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, sidecar)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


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
        if parsed.path != "/api/clips":
            self.send_error_json(HTTPStatus.NOT_FOUND, "Not found.")
            return
        self.handle_post_clips(parsed.query)

    def handle_get_clips(self, query: str) -> None:
        params = urllib.parse.parse_qs(query)
        video_value = (params.get("video") or [""])[0]
        try:
            video = resolve_video(video_value)
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return
        clips = read_clips(sidecar_path(video))
        self.send_json({"video": relative_to_root(video), "clips": clips})

    def handle_post_clips(self, query: str) -> None:
        params = urllib.parse.parse_qs(query)
        video_value = (params.get("video") or [""])[0]
        try:
            video = resolve_video(video_value)
        except ValueError as error:
            self.send_error_json(HTTPStatus.BAD_REQUEST, str(error))
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 5_000_000:
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Invalid request body.")
            return

        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_error_json(HTTPStatus.BAD_REQUEST, "Invalid JSON.")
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
