"""Lightweight Raspberry Pi health monitoring.

Everything comes from /proc and /sys (readable inside the container without extra
privileges), sampled once a minute. 24 h of samples are kept in memory (~1440 small
tuples), so there is no database load and no extra dependency.

Inside Docker: /proc/stat, /proc/meminfo, /proc/loadavg and /proc/uptime describe the
whole Pi; /proc/<pid> only lists this container's processes (app + Chromium), which is
exactly what we want for "app memory".
"""

import os
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

PROC = Path(os.environ.get("SYSMON_PROC", "/proc"))
SYS = Path(os.environ.get("SYSMON_SYS", "/sys"))

HISTORY_MINUTES = 24 * 60
TEMP_ALERT_C = 80.0          # the Pi 3B+ starts soft-throttling at 60 °C and hard-throttles at 85 °C
ALERT_COOLDOWN_S = 6 * 3600

# Bits of the firmware "get_throttled" value (same as `vcgencmd get_throttled`).
THROTTLE_BITS = {
    0: "under-voltage now",
    1: "ARM frequency capped now",
    2: "throttled now",
    3: "soft temperature limit now",
    16: "under-voltage has occurred",
    17: "frequency capping has occurred",
    18: "throttling has occurred",
    19: "soft temperature limit has occurred",
}


@dataclass
class Sample:
    ts: float
    cpu_pct: float | None
    temp_c: float | None
    mem_used_pct: float | None
    app_mem_mb: float | None
    load1: float | None


history: deque[Sample] = deque(maxlen=HISTORY_MINUTES)
_prev_cpu: tuple[int, int] | None = None
_last_alert: dict[str, float] = {}
_started = time.time()


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


# ---- individual readings ---------------------------------------------------------
def cpu_times() -> tuple[int, int] | None:
    """(busy, total) jiffies over all CPUs."""
    line = (_read(PROC / "stat") or "").splitlines()[:1]
    if not line or not line[0].startswith("cpu "):
        return None
    vals = [int(v) for v in line[0].split()[1:]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
    total = sum(vals[:8])  # exclude guest columns (already counted in user)
    return total - idle, total


def cpu_percent() -> float | None:
    global _prev_cpu
    now = cpu_times()
    if now is None:
        return None
    prev, _prev_cpu = _prev_cpu, now
    if prev is None or now[1] <= prev[1]:
        return None
    return round(100 * (now[0] - prev[0]) / (now[1] - prev[1]), 1)


def temperature_c() -> float | None:
    raw = _read(SYS / "class/thermal/thermal_zone0/temp")
    try:
        return round(int(raw) / 1000, 1) if raw else None
    except ValueError:
        return None


def meminfo() -> dict[str, int]:
    out = {}
    for line in (_read(PROC / "meminfo") or "").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            out[key] = int(parts[0])  # kB
    return out


def app_memory_mb() -> float | None:
    """Resident memory of every process visible to us (= this container: Python + Chromium)."""
    total_kb = 0
    found = False
    try:
        pids = [p for p in PROC.iterdir() if p.name.isdigit()]
    except OSError:
        return None
    for pid in pids:
        for line in (_read(pid / "status") or "").splitlines():
            if line.startswith("VmRSS:"):
                total_kb += int(line.split()[1])
                found = True
                break
    return round(total_kb / 1024, 1) if found else None


def load_average() -> tuple[float, float, float] | None:
    parts = (_read(PROC / "loadavg") or "").split()
    try:
        return float(parts[0]), float(parts[1]), float(parts[2])
    except (IndexError, ValueError):
        return None


def uptime_s() -> float | None:
    raw = (_read(PROC / "uptime") or "").split()
    try:
        return float(raw[0])
    except (IndexError, ValueError):
        return None


def cpu_freq_mhz() -> int | None:
    raw = _read(SYS / "devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
    return int(raw) // 1000 if raw and raw.isdigit() else None


def throttled() -> list[str] | None:
    """Decoded firmware throttle flags, or None when the kernel doesn't expose them."""
    raw = _read(SYS / "devices/platform/soc/soc:firmware/get_throttled")
    if raw is None:
        # Older/newer kernels: the rpi_volt hwmon only reports under-voltage.
        for hw in (SYS / "class/hwmon").glob("hwmon*"):
            if _read(hw / "name") == "rpi_volt":
                alarm = _read(hw / "in0_lcrit_alarm")
                return ["under-voltage now"] if alarm == "1" else []
        return None
    try:
        value = int(raw, 16)
    except ValueError:
        return None
    return [label for bit, label in THROTTLE_BITS.items() if value & (1 << bit)]


def disk_usage(path: str) -> tuple[float, float] | None:
    """(used GB, total GB) of the filesystem holding ``path``."""
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    return round((total - free) / 1e9, 1), round(total / 1e9, 1)


# ---- sampling ----------------------------------------------------------------------
def take_sample() -> Sample:
    mem = meminfo()
    mem_pct = None
    if mem.get("MemTotal") and "MemAvailable" in mem:
        mem_pct = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
    load = load_average()
    s = Sample(
        ts=time.time(),
        cpu_pct=cpu_percent(),
        temp_c=temperature_c(),
        mem_used_pct=mem_pct,
        app_mem_mb=app_memory_mb(),
        load1=load[0] if load else None,
    )
    history.append(s)
    return s


async def sample_job() -> None:
    """Scheduler job: record a sample and warn on Telegram about heat / power problems."""
    s = take_sample()
    problems = []
    if s.temp_c is not None and s.temp_c >= TEMP_ALERT_C:
        problems.append(("temp", f"🌡️ Pi is hot: {s.temp_c:.0f} °C"))
    flags = throttled() or []
    if "under-voltage now" in flags:
        problems.append(("volt", "⚡ Pi reports under-voltage: use a proper 5.1 V / 2.5 A power supply"))
    now = time.time()
    for key, text in problems:
        if now - _last_alert.get(key, 0) >= ALERT_COOLDOWN_S:
            _last_alert[key] = now
            from app.db import log_event
            from app.notify import telegram

            log_event(text, "warn", "system")
            await telegram.send(text)


def snapshot(data_dir: str) -> dict:
    """Everything the System page shows, computed on request."""
    mem = meminfo()
    load = load_average()
    latest = history[-1] if history else take_sample()
    return {
        "latest": asdict(latest),
        "cpu_count": os.cpu_count(),
        "cpu_freq_mhz": cpu_freq_mhz(),
        "load": load,
        "mem_total_mb": round(mem.get("MemTotal", 0) / 1024),
        "mem_available_mb": round(mem.get("MemAvailable", 0) / 1024),
        "swap_total_mb": round(mem.get("SwapTotal", 0) / 1024),
        "swap_used_mb": round((mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) / 1024),
        "disk": disk_usage(data_dir),
        "uptime_s": uptime_s(),
        "app_uptime_s": time.time() - _started,
        "throttled": throttled(),
    }


# ---- tiny server-side charts ------------------------------------------------------------
def series(field: str, hours: float = 24) -> list[tuple[float, float]]:
    cutoff = time.time() - hours * 3600
    return [(s.ts, v) for s in history if s.ts >= cutoff and (v := getattr(s, field)) is not None]


def sparkline(points: list[tuple[float, float]], lo: float, hi: float, width: int = 600, height: int = 80) -> str:
    """SVG polyline points for ``points`` scaled into the box; empty string if too few points."""
    if len(points) < 2:
        return ""
    t0, t1 = points[0][0], points[-1][0]
    span_t = max(t1 - t0, 1)
    span_v = max(hi - lo, 1e-9)
    coords = []
    for t, v in points:
        x = (t - t0) / span_t * width
        y = height - (min(max(v, lo), hi) - lo) / span_v * height
        coords.append(f"{x:.1f},{y:.1f}")
    return " ".join(coords)


def human_duration(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m"
