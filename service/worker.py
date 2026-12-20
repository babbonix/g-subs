"""Background threads: extract audio, transcribe on the GPU, clean up disk, publish metrics."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path

from gsubs import thermal
from gsubs.audio import extract_audio, has_audio, probe_duration
from gsubs.cleanup import Glossary
from gsubs.engines import DEFAULT_PRESET, PRESETS, WhisperCpp, model_path
from gsubs.pipeline import transcribe_audio
from gsubs.srt import Cue, format_srt, format_vtt, write_atomic

from .config import settings
from .store import Store


class Paths:
    def __init__(self, root: Path):
        self.root = root
        self.uploads = root / "uploads"
        self.jobs = root / "jobs"
        self.uploads.mkdir(parents=True, exist_ok=True)
        self.jobs.mkdir(parents=True, exist_ok=True)

    def upload(self, job_id: str) -> Path:
        return self.uploads / f"{job_id}.part"

    def job(self, job_id: str) -> Path:
        return self.jobs / job_id

    def audio(self, job_id: str) -> Path:
        return self.job(job_id) / "audio.flac"

    def srt(self, job_id: str) -> Path:
        return self.job(job_id) / "subtitles.srt"

    def cues(self, job_id: str) -> Path:
        return self.job(job_id) / "cues.json"


def dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


class Worker:
    def __init__(self, store: Store, paths: Paths):
        self.store, self.paths = store, paths
        self.wake_extract = threading.Event()
        self.wake_transcribe = threading.Event()
        self.current: str | None = None
        self.gate = thermal.ThermalGate(settings.pause_c, settings.resume_c, log=self.log)
        self.totals = {"audio": 0.0, "wall": 0.0, "jobs_done": 0, "jobs_failed": 0, "last_rtf": 0.0}
        self.started = time.time()

    @staticmethod
    def log(message: str) -> None:
        print(message, flush=True)

    def start(self) -> None:
        # A restart in the middle of work: put jobs back in line. Finished chunks are kept and reused.
        for job in self.store.by_status("extracting"):
            self.store.update(job["id"], status="uploaded", note="ripreso dopo un riavvio")
        for job in self.store.by_status("transcribing"):
            self.store.update(job["id"], status="queued", note="ripreso dopo un riavvio")
        for target in (self._extract_loop, self._transcribe_loop, self._janitor_loop, self._metrics_loop):
            threading.Thread(target=target, daemon=True, name=target.__name__).start()

    # --- extraction: free the upload's disk as soon as possible ---------------

    def _extract_loop(self) -> None:
        while True:
            jobs = self.store.by_status("uploaded")
            if not jobs:
                self.wake_extract.wait(30)
                self.wake_extract.clear()
                continue
            job = jobs[0]
            if not self.store.claim(job["id"], "uploaded", "extracting"):
                continue
            try:
                self._extract(job)
            except Exception as error:  # noqa: BLE001 - a broken file must not stop the thread
                self._fail(job["id"], f"Non riesco a leggere l'audio: {error}")
            finally:
                self.paths.upload(job["id"]).unlink(missing_ok=True)

    def _extract(self, job: dict) -> None:
        source = self.paths.upload(job["id"])
        if not has_audio(source):
            raise RuntimeError("il file non contiene una traccia audio")
        self.store.update(job["id"], note="estraggo l'audio")
        target = self.paths.audio(job["id"])
        extract_audio(source, target)
        duration = probe_duration(target) or 0
        source.unlink(missing_ok=True)
        self.store.update(job["id"], status="queued", duration=duration, note="in coda", received=job["size"])
        self.wake_transcribe.set()

    # --- transcription: one job at a time on the GPU --------------------------

    def _transcribe_loop(self) -> None:
        while True:
            jobs = self.store.by_status("queued")
            if not jobs:
                self.wake_transcribe.wait(30)
                self.wake_transcribe.clear()
                continue
            job = jobs[0]
            if not self.store.claim(job["id"], "queued", "transcribing"):
                continue
            self.current = job["id"]
            try:
                self._transcribe(job)
            except Exception as error:  # noqa: BLE001
                traceback.print_exc()
                self._fail(job["id"], f"Trascrizione non riuscita: {error}")
            finally:
                self.current = None

    def _transcribe(self, job: dict) -> None:
        job_id = job["id"]
        preset = PRESETS.get(job["preset"], PRESETS[DEFAULT_PRESET])
        glossary = Glossary.parse(job["glossary"] or "")
        engine = WhisperCpp(
            settings.whisper_cli, model_path(preset.model, settings.models_dir, download=False),
            preset, job["language"], glossary.prompt(),
        )
        started = time.time()
        self.store.update(job_id, started=started, note="trascrivo", progress=0.0)

        def progress(fraction: float, note: str) -> None:
            if self.store.job(job_id) is None or self.store.job(job_id)["status"] == "canceled":
                raise InterruptedError("annullato")
            self.store.update(job_id, progress=round(min(fraction, 0.999), 4), note=note)

        paused_before = self.gate.paused_seconds

        def before_chunk() -> None:
            self.gate.wait(on_pause=lambda r: self.store.update(job_id, note=f"in pausa: mini PC a {r.cpu_c:.0f} °C, riprendo sotto {settings.resume_c:.0f} °C"))

        try:
            cues, stats = transcribe_audio(
                self.paths.audio(job_id), engine, self.paths.job(job_id) / "work", glossary,
                progress, before_chunk, settings.chunk_seconds, log=self.log,
            )
        except InterruptedError:
            return
        if (current := self.store.job(job_id)) is None or current["status"] == "canceled":
            return
        self._save(job_id, cues)
        shutil.rmtree(self.paths.job(job_id) / "work", ignore_errors=True)
        wall = time.time() - started
        # rtf from the time spent transcribing (summed over parts, survives restarts), not waiting
        stats.update(wall=round(wall, 1), rtf=round(stats["seconds"] / max(stats["duration"], 1), 3), cues=len(cues),
                     paused=round(self.gate.paused_seconds - paused_before, 1))
        self.totals["audio"] += stats["duration"]
        self.totals["wall"] += stats["seconds"]
        self.totals["jobs_done"] += 1
        self.totals["last_rtf"] = stats["rtf"]
        self.store.update(job_id, status="done", progress=1.0, note="", finished=time.time(), stats=stats)
        self.log(f"done {job_id}: {stats}")

    def _save(self, job_id: str, cues: list[Cue]) -> None:
        write_atomic(self.paths.srt(job_id), format_srt(cues))
        write_atomic(self.paths.cues(job_id), json.dumps([c.to_dict() for c in cues], ensure_ascii=False))

    def save_edit(self, job_id: str, cues: list[Cue]) -> None:
        self._save(job_id, cues)

    def vtt(self, job_id: str, cues: list[Cue]) -> str:
        return format_vtt(cues)

    def _fail(self, job_id: str, message: str) -> None:
        self.totals["jobs_failed"] += 1
        self.store.update(job_id, status="failed", error=message[:500], note="", finished=time.time())
        self.log(f"failed {job_id}: {message}")

    # --- disk ------------------------------------------------------------------

    def usage(self) -> dict:
        used = dir_size(self.paths.root)
        pending = sum(max(j["size"] - j["received"], 0) for j in self.store.by_status("uploading"))
        free = shutil.disk_usage(self.paths.root).free
        return {"used": used, "pending": pending, "quota": settings.quota_bytes, "host_free": free,
                "min_free": settings.min_free_bytes}

    def room_for(self, size: int) -> str | None:
        """None if an upload of this size fits, else why not (in Italian, for the user)."""
        u = self.usage()
        if size > settings.max_upload_bytes:
            return f"File troppo grande: massimo {settings.max_upload_bytes / 1024**3:.0f} GB."
        if u["used"] + u["pending"] + size > settings.quota_bytes:
            return "Spazio del servizio esaurito: aspetta che finiscano i lavori in corso o elimina quelli vecchi."
        if u["host_free"] - u["pending"] - size < settings.min_free_bytes:
            return "Il disco del mini PC è quasi pieno: riprova più tardi."
        return None

    def _janitor_loop(self) -> None:
        while True:
            try:
                self._janitor()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            time.sleep(600)

    def _janitor(self) -> None:
        now = time.time()
        for job in self.store.by_status("uploading"):
            if now - job["updated"] > settings.stale_upload_hours * 3600:
                self.paths.upload(job["id"]).unlink(missing_ok=True)
                self.store.update(job["id"], status="failed", error="Caricamento interrotto e scaduto.")
        for job in self.store.jobs(limit=100000):
            ended = job["finished"] or job["updated"]
            if job["status"] in ("done", "failed", "canceled"):
                audio = self.paths.audio(job["id"])
                if audio.exists() and now - ended > settings.audio_ttl_hours * 3600:
                    audio.unlink(missing_ok=True)
                    self.store.update(job["id"], audio_deleted=1)
                if now - ended > settings.result_ttl_days * 86400:
                    self.remove(job["id"])
        # Orphans: files of jobs that no longer exist.
        known = {j["id"] for j in self.store.jobs(limit=100000)}
        for part in self.paths.uploads.glob("*.part"):
            if part.stem not in known:
                part.unlink(missing_ok=True)
        for folder in self.paths.jobs.iterdir():
            if folder.name not in known:
                shutil.rmtree(folder, ignore_errors=True)

    def remove(self, job_id: str) -> None:
        self.paths.upload(job_id).unlink(missing_ok=True)
        shutil.rmtree(self.paths.job(job_id), ignore_errors=True)
        self.store.delete_job(job_id)

    # --- metrics for Prometheus (node-exporter textfile collector) -----------

    def _metrics_loop(self) -> None:
        while True:
            try:
                self.write_metrics()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            time.sleep(30)

    def snapshot(self) -> dict:
        reading = thermal.read()
        queued = self.store.by_status("queued", "transcribing")
        queue_audio = sum((j["duration"] or 0) * (1 - (j["progress"] or 0)) for j in queued)
        return {
            "sensors": reading.to_dict(),
            "paused": self.gate.paused,
            "current": self.current,
            "queue": len(queued),
            "queue_audio": round(queue_audio, 1),
            "queue_eta": round(queue_audio * (self.totals["last_rtf"] or settings.expected_rtf)),
            "disk": self.usage(),
            "pause_c": settings.pause_c,
            "resume_c": settings.resume_c,
        }

    def write_metrics(self) -> None:
        if not settings.metrics_file:
            return
        s = self.snapshot()
        counts = self.store.status_counts()
        lines = [
            "# HELP gsubs_jobs Transcription jobs by status.",
            "# TYPE gsubs_jobs gauge",
            *[f'gsubs_jobs{{status="{k}"}} {v}' for k, v in sorted(counts.items())],
            "# TYPE gsubs_busy gauge", f"gsubs_busy {1 if s['current'] else 0}",
            "# TYPE gsubs_thermal_paused gauge", f"gsubs_thermal_paused {1 if s['paused'] else 0}",
            "# TYPE gsubs_thermal_pause_seconds_total counter", f"gsubs_thermal_pause_seconds_total {self.gate.paused_seconds:.1f}",
            "# TYPE gsubs_queue_audio_seconds gauge", f"gsubs_queue_audio_seconds {s['queue_audio']}",
            "# TYPE gsubs_transcribed_audio_seconds_total counter", f"gsubs_transcribed_audio_seconds_total {self.totals['audio']:.1f}",
            "# TYPE gsubs_transcribe_wall_seconds_total counter", f"gsubs_transcribe_wall_seconds_total {self.totals['wall']:.1f}",
            "# TYPE gsubs_jobs_finished_total counter",
            f'gsubs_jobs_finished_total{{result="done"}} {self.totals["jobs_done"]}',
            f'gsubs_jobs_finished_total{{result="failed"}} {self.totals["jobs_failed"]}',
            "# TYPE gsubs_last_rtf gauge", f"gsubs_last_rtf {self.totals['last_rtf']}",
            "# TYPE gsubs_disk_used_bytes gauge", f"gsubs_disk_used_bytes {s['disk']['used']}",
            "# TYPE gsubs_disk_quota_bytes gauge", f"gsubs_disk_quota_bytes {s['disk']['quota']}",
            "# TYPE gsubs_up gauge", "gsubs_up 1",
        ]
        target = settings.metrics_file
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_text("\n".join(lines) + "\n")
        tmp.replace(target)


def run_quiet(command: list[str]) -> None:
    subprocess.run(command, check=True, capture_output=True)
