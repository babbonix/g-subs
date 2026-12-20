"""Host temperature and power from Linux hwmon, and a gate that waits for the box to cool down."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HWMON = Path("/sys/class/hwmon")


def _read(path: Path) -> float | None:
    try:
        return float(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _chip(name: str) -> Path | None:
    for chip in sorted(HWMON.glob("hwmon*")):
        if (_read_text(chip / "name") or "") == name:
            return chip
    return None


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


@dataclass
class Reading:
    cpu_c: float | None  # AMD Tctl (k10temp), or the hottest sensor elsewhere
    gpu_c: float | None  # amdgpu edge
    power_w: float | None  # APU package power (amdgpu power1_average)

    def to_dict(self) -> dict:
        return {"cpu_c": self.cpu_c, "gpu_c": self.gpu_c, "power_w": self.power_w}


def read() -> Reading:
    cpu = gpu = power = None
    if chip := _chip("k10temp"):
        cpu = _read(chip / "temp1_input")
    elif chip := _chip("coretemp"):
        cpu = _read(chip / "temp1_input")
    if chip := _chip("amdgpu"):
        gpu = _read(chip / "temp1_input")
        power = _read(chip / "power1_average") or _read(chip / "power1_input")
    if cpu is None:
        temps = [v for p in HWMON.glob("hwmon*/temp*_input") if (v := _read(p)) is not None]
        cpu = max(temps) if temps else None
    return Reading(
        cpu / 1000 if cpu is not None else None,
        gpu / 1000 if gpu is not None else None,
        power / 1_000_000 if power is not None else None,
    )


class ThermalGate:
    """Pause work while the box is too hot, with hysteresis.

    The Ryzen 7640HS throttles near 100 °C. Pausing at `pause_c` and resuming
    below `resume_c` keeps sustained jobs away from that and from the fan
    curve's loud end, at the cost of some minutes on long films.
    """

    def __init__(self, pause_c: float = 88.0, resume_c: float = 75.0, log: Callable[[str], None] = print):
        self.pause_c, self.resume_c, self.log = pause_c, resume_c, log
        self.paused_seconds = 0.0
        self.paused = False

    def hot(self, reading: Reading) -> bool:
        temps = [t for t in (reading.cpu_c, reading.gpu_c) if t is not None]
        return bool(temps) and max(temps) >= self.pause_c

    def wait(self, on_pause: Callable[[Reading], None] | None = None, poll: float = 5.0) -> None:
        reading = read()
        if not self.hot(reading):
            return
        self.paused = True
        self.log(f"  too hot ({reading.cpu_c} °C CPU, {reading.gpu_c} °C GPU): pausing")
        start = time.monotonic()
        while True:
            if on_pause:
                on_pause(reading)
            time.sleep(poll)
            reading = read()
            temps = [t for t in (reading.cpu_c, reading.gpu_c) if t is not None]
            if not temps or max(temps) <= self.resume_c:
                break
        self.paused = False
        self.paused_seconds += time.monotonic() - start
        self.log(f"  cooled to {reading.cpu_c} °C: resuming")
