"""Transcription as a service: upload a clip or a film, get Greek subtitles back.

Runs on the mini PC behind the Cloudflare tunnel. People sign in with the
homelab's accounts (shared cookie on .davideghiotto.it) and must be on
ALLOWED_EMAILS; scripts use personal tokens made on the page.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from gsubs.cleanup import problems
from gsubs.engines import DEFAULT_PRESET, PRESETS
from gsubs.srt import Cue, format_srt, format_vtt

from .config import settings
from .store import Store
from .worker import Paths, Worker

COOKIE = "__Secure-homelab.session_token"
WEB = Path(__file__).parent / "web"
LANGUAGES = {"el": "Greco", "it": "Italiano", "en": "Inglese", "es": "Spagnolo", "fr": "Francese", "de": "Tedesco"}

store = Store(settings.data_dir / "gsubs.sqlite3")
paths = Paths(settings.data_dir)
worker = Worker(store, paths)
app = FastAPI(title="g-subs", docs_url=None, redoc_url=None, openapi_url=None)


@app.on_event("startup")
def _start() -> None:
    worker.start()


# --- auth ----------------------------------------------------------------------

_sessions: dict[str, tuple[str | None, float]] = {}


def _accounts_email(cookie: str) -> str | None:
    """Who the shared homelab cookie belongs to, asked to accounts and cached for 5 minutes."""
    key = hashlib.sha256(cookie.encode()).hexdigest()
    cached = _sessions.get(key)
    if cached and cached[1] > time.time():
        return cached[0]
    request = urllib.request.Request(
        f"{settings.accounts_url}/api/me",
        headers={"Cookie": f"{COOKIE}={cookie}", "Accept": "application/json", "User-Agent": "g-subs"},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            email = (json.load(response).get("user") or {}).get("email")
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            email = None
        else:
            raise HTTPException(502, "Il servizio di accesso non risponde, riprova tra poco.") from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise HTTPException(502, "Il servizio di accesso non risponde, riprova tra poco.") from error
    email = email.lower() if email else None
    _sessions[key] = (email, time.time() + (300 if email else 30))
    if len(_sessions) > 1000:
        _sessions.clear()
    return email


class User(BaseModel):
    email: str
    admin: bool
    via_token: bool


def current_user(request: Request) -> User:
    email: str | None = None
    via_token = False
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        email = store.token_owner(header[7:].strip())
        via_token = True
        if not email:
            raise HTTPException(401, "Token non valido.")
    elif settings.dev_email:
        email = settings.dev_email
    elif cookie := request.cookies.get(COOKIE):
        email = _accounts_email(cookie)
    if not email:
        raise HTTPException(401, "Accedi per continuare.")
    if email not in settings.allowed_emails and email not in settings.admin_emails:
        raise HTTPException(403, "Il tuo account non è abilitato a questo servizio: chiedi a Davide.")
    # The cookie is shared by every *.davideghiotto.it app, so a page on a sibling
    # subdomain could post with it. A custom header forces a CORS preflight that
    # nobody else passes.
    if not via_token and request.method not in ("GET", "HEAD") and request.headers.get("x-gsubs") != "1":
        raise HTTPException(403, "Richiesta rifiutata.")
    return User(email=email, admin=email in settings.admin_emails, via_token=via_token)


def own_job(job_id: str, user: User) -> dict:
    job = store.job(job_id)
    if not job or (job["owner"] != user.email and not user.admin):
        raise HTTPException(404, "Lavoro non trovato.")
    return job


# --- API -----------------------------------------------------------------------


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/me")
def me(user: User = Depends(current_user)) -> dict:
    return {
        "email": user.email, "admin": user.admin,
        "presets": [{"id": p.name, "label": p.label} for p in PRESETS.values()],
        "default_preset": DEFAULT_PRESET, "languages": LANGUAGES,
        "chunk_bytes": settings.chunk_bytes, "max_upload_bytes": settings.max_upload_bytes,
        "login_url": f"{settings.accounts_url}/login?next=",
    }


@app.get("/api/status")
def status(user: User = Depends(current_user)) -> dict:
    return worker.snapshot()


def public_job(job: dict) -> dict:
    keep = ("id", "owner", "name", "status", "size", "received", "duration", "language", "preset", "progress",
            "note", "error", "stats", "created", "started", "finished", "audio_deleted")
    out = {k: job[k] for k in keep}
    if job["status"] == "transcribing" and job["duration"]:
        rtf = worker.totals["last_rtf"] or settings.expected_rtf
        out["eta"] = round(job["duration"] * (1 - job["progress"]) * rtf)
    return out


@app.get("/api/jobs")
def list_jobs(user: User = Depends(current_user), all: bool = False) -> list[dict]:
    jobs = store.jobs(None if (all and user.admin) else user.email)
    return [public_job(j) for j in jobs]


class NewJob(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    size: int = Field(gt=0)
    language: str = "el"
    preset: str = DEFAULT_PRESET
    glossary: str = Field(default="", max_length=5000)


@app.post("/api/jobs")
def create_job(body: NewJob, user: User = Depends(current_user)) -> dict:
    if body.language not in LANGUAGES:
        raise HTTPException(400, "Lingua non supportata.")
    if body.preset not in PRESETS:
        raise HTTPException(400, "Preset sconosciuto.")
    if store.count_active(user.email) >= settings.max_active_per_user:
        raise HTTPException(429, "Hai già troppi lavori in corso: aspetta che finiscano.")
    if reason := worker.room_for(body.size):
        raise HTTPException(507, reason)
    name = re.sub(r"[\x00-\x1f/\\]", "_", body.name).strip()[:200] or "file"
    job = store.create_job(user.email, name, body.size, body.language, body.preset, body.glossary)
    return {**public_job(job), "chunk_bytes": settings.chunk_bytes}


@app.put("/api/jobs/{job_id}/upload")
async def upload_chunk(job_id: str, request: Request, offset: int, user: User = Depends(current_user)) -> dict:
    """Append one piece of the file. Resumable: the client asks the job for `received` and continues from there."""
    job = own_job(job_id, user)
    if job["status"] != "uploading":
        raise HTTPException(409, "Questo lavoro non accetta altri dati.")
    if offset != job["received"]:
        raise HTTPException(409, f"Atteso offset {job['received']}.")
    target = paths.upload(job_id)
    written = 0
    limit = min(settings.chunk_bytes, job["size"] - offset)
    with open(target, "r+b" if target.exists() else "wb") as handle:
        handle.seek(offset)
        handle.truncate()
        async for piece in request.stream():
            written += len(piece)
            if written > limit:
                handle.truncate(offset)
                raise HTTPException(413, "Pezzo troppo grande.")
            handle.write(piece)
    received = offset + written
    store.update(job_id, received=received)
    return {"received": received, "size": job["size"]}


@app.post("/api/jobs/{job_id}/complete")
def complete_upload(job_id: str, user: User = Depends(current_user)) -> dict:
    job = own_job(job_id, user)
    if job["status"] != "uploading":
        raise HTTPException(409, "Caricamento già concluso.")
    if job["received"] != job["size"]:
        raise HTTPException(409, f"Mancano {job['size'] - job['received']} byte.")
    store.update(job_id, status="uploaded", note="in attesa di estrarre l'audio")
    worker.wake_extract.set()
    return public_job(store.job(job_id))


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, user: User = Depends(current_user)) -> dict:
    return public_job(own_job(job_id, user))


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str, user: User = Depends(current_user)) -> dict:
    job = own_job(job_id, user)
    if job["status"] in ("done", "failed", "canceled"):
        return public_job(job)
    store.update(job_id, status="canceled", note="", finished=time.time())
    paths.upload(job_id).unlink(missing_ok=True)
    return public_job(store.job(job_id))


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: str, user: User = Depends(current_user)) -> dict:
    job = own_job(job_id, user)
    if job["status"] not in ("failed", "canceled", "done"):
        raise HTTPException(409, "Il lavoro è ancora in corso.")
    if not paths.audio(job_id).exists():
        raise HTTPException(410, "L'audio è già stato eliminato: carica di nuovo il file.")
    store.update(job_id, status="queued", error="", progress=0, note="in coda", finished=None)
    worker.wake_transcribe.set()
    return public_job(store.job(job_id))


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str, user: User = Depends(current_user)) -> dict:
    job = own_job(job_id, user)
    if job["status"] == "transcribing":
        store.update(job_id, status="canceled")
    worker.remove(job_id)
    return {"ok": True}


def _cues(job_id: str) -> list[Cue]:
    file = paths.cues(job_id)
    if not file.exists():
        raise HTTPException(404, "Sottotitoli non ancora pronti.")
    return [Cue(c["start"], c["end"], c["text"]) for c in json.loads(file.read_text(encoding="utf-8"))]


def _download_name(job: dict, ext: str) -> str:
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", job["name"])
    return re.sub(r'[^\w\-. ]+', "_", stem) + ext


@app.get("/api/jobs/{job_id}/subtitles")
def subtitles(job_id: str, format: str = "srt", user: User = Depends(current_user)) -> Response:
    job = own_job(job_id, user)
    cues = _cues(job_id)
    if format == "json":
        return JSONResponse([{**c.to_dict(), "problems": problems(c)} for c in cues])
    text, ext, media = (format_vtt(cues), ".vtt", "text/vtt") if format == "vtt" else (format_srt(cues), ".srt", "application/x-subrip")
    name = _download_name(job, ext)
    return PlainTextResponse(text, media_type=f"{media}; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.request.quote(name)}"})


class CueIn(BaseModel):
    start: float
    end: float
    text: str = Field(max_length=2000)


@app.put("/api/jobs/{job_id}/subtitles")
def save_subtitles(job_id: str, cues: list[CueIn], user: User = Depends(current_user)) -> dict:
    own_job(job_id, user)
    if len(cues) > 20000:
        raise HTTPException(400, "Troppe righe.")
    clean = []
    for c in cues:
        if not (math.isfinite(c.start) and math.isfinite(c.end)) or c.end <= c.start or c.start < 0:
            raise HTTPException(400, "Tempi non validi.")
        if c.text.strip():
            clean.append(Cue(c.start, c.end, c.text.strip()))
    clean.sort(key=lambda c: c.start)
    worker.save_edit(job_id, clean)
    return {"ok": True, "count": len(clean)}


class NewToken(BaseModel):
    label: str = Field(default="", max_length=60)


@app.get("/api/tokens")
def tokens(user: User = Depends(current_user)) -> list[dict]:
    return store.tokens(user.email)


@app.post("/api/tokens")
def create_token(body: NewToken, user: User = Depends(current_user)) -> dict:
    if user.via_token:
        raise HTTPException(403, "Crea i token dalla pagina web.")
    raw, info = store.create_token(user.email, body.label)
    return {"token": raw, **info}


@app.delete("/api/tokens/{token_id}")
def delete_token(token_id: str, user: User = Depends(current_user)) -> dict:
    if not store.delete_token(user.email, token_id):
        raise HTTPException(404, "Token non trovato.")
    return {"ok": True}


@app.exception_handler(HTTPException)
async def _errors(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


# --- page ----------------------------------------------------------------------


@app.middleware("http")
async def _headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if not request.url.path.startswith("/api/"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
            "img-src 'self' data:; connect-src 'self'; media-src 'self' blob:; frame-ancestors 'none'",
        )
    return response


def _page() -> str:
    """index.html with each asset URL carrying a hash of its content.

    Cloudflare caches /static for hours; a new URL per version means a deploy
    is visible at once, with no stale stylesheet under new markup.
    """
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for name in ("styles.css", "app.js"):
        digest = hashlib.sha256((WEB / name).read_bytes()).hexdigest()[:10]
        html = html.replace(f"/static/{name}", f"/static/{name}?v={digest}")
    return html


PAGE = _page()


@app.get("/")
def index() -> Response:
    return Response(PAGE, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=WEB), name="static")
