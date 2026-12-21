"""Settings from the environment. Defaults fit the mini PC; see service/.env.example."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _list(name: str) -> list[str]:
    return [p.strip().lower() for p in os.environ.get(name, "").split(",") if p.strip()]


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


GB = 1024**3


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path(os.environ.get("DATA_DIR", "/data"))
    models_dir: Path = Path(os.environ.get("MODELS_DIR", "/models"))
    metrics_file: Path | None = Path(os.environ["METRICS_FILE"]) if os.environ.get("METRICS_FILE") else None
    whisper_cli: str = os.environ.get("WHISPER_CLI", "whisper-cli")

    accounts_url: str = os.environ.get("ACCOUNTS_URL", "https://accounts.davideghiotto.it").rstrip("/")
    public_url: str = os.environ.get("PUBLIC_URL", "https://subs.davideghiotto.it").rstrip("/")
    allowed_emails: tuple[str, ...] = tuple(_list("ALLOWED_EMAILS"))
    admin_emails: tuple[str, ...] = tuple(_list("ADMIN_EMAILS"))
    dev_email: str = os.environ.get("DEV_EMAIL", "") if os.environ.get("DEV_MODE") == "1" else ""

    # Disk: the service never holds more than quota_gb, and stops taking uploads
    # before the host's free space drops under min_free_gb.
    quota_bytes: int = int(_float("QUOTA_GB", 20) * GB)
    min_free_bytes: int = int(_float("MIN_FREE_GB", 40) * GB)
    max_upload_bytes: int = int(_float("MAX_UPLOAD_GB", 8) * GB)
    chunk_bytes: int = int(_float("UPLOAD_CHUNK_MB", 64) * 1024**2)  # under Cloudflare's 100 MB request cap
    audio_ttl_hours: float = _float("AUDIO_TTL_HOURS", 24)
    result_ttl_days: float = _float("RESULT_TTL_DAYS", 30)
    stale_upload_hours: float = _float("STALE_UPLOAD_HOURS", 12)
    max_active_per_user: int = int(_float("MAX_ACTIVE_PER_USER", 20))

    # Heat: pause between chunks when the APU reaches pause_c, resume under resume_c.
    pause_c: float = _float("PAUSE_C", 88)
    resume_c: float = _float("RESUME_C", 75)
    chunk_seconds: float = _float("CHUNK_SECONDS", 300)
    # Measured speed of the default preset (wall seconds per audio second), used for ETAs.
    expected_rtf: float = _float("EXPECTED_RTF", 0.33)


settings = Settings()
