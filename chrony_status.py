"""
chrony_status.py – how well is this machine's clock synced?

PyTV players agree with each other only as well as their system clocks do,
so every device that should play together ought to run chrony (or another
NTP client).  This reads `chronyc -c tracking` (cached) for diagnostics.
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time

_CACHE: dict = {}
_LOCK = threading.Lock()
_TTL = 10.0


def tracking() -> dict:
    """
    {'available': bool, 'synced': bool, 'offset_ms', 'rms_offset_ms',
     'freq_ppm', 'skew_ppm', 'root_delay_ms', 'root_dispersion_ms',
     'max_error_ms', 'stratum', 'reference', 'leap'}  – cached 10 s.
    max_error_ms is chrony's bound on the clock error:
        |offset| + root_dispersion + root_delay / 2
    """
    with _LOCK:
        if _CACHE and time.monotonic() - _CACHE["_t"] < _TTL:
            return {k: v for k, v in _CACHE.items() if k != "_t"}
        res = _query()
        _CACHE.clear()
        _CACHE.update(res, _t=time.monotonic())
        return res


def _query() -> dict:
    if not shutil.which("chronyc"):
        return {"available": False, "synced": False, "error": "chronyc not installed"}
    try:
        out = subprocess.run(["chronyc", "-c", "tracking"], capture_output=True,
                             text=True, timeout=2).stdout.strip()
        return parse(out)
    except Exception as exc:                      # noqa: BLE001
        return {"available": False, "synced": False, "error": str(exc)}


def parse(csv_line: str) -> dict:
    """Parse one line of `chronyc -c tracking`."""
    f = csv_line.split(",")
    if len(f) < 14:
        return {"available": False, "synced": False,
                "error": csv_line or "chronyd not running"}
    ms = lambda x: round(float(x) * 1000, 4)        # noqa: E731
    offset, root_delay, root_disp = float(f[4]), float(f[10]), float(f[11])
    leap = f[13]
    stratum = int(f[2])
    return {
        "available": True,
        "synced": leap != "Not synchronised" and 0 < stratum < 16,
        "reference": f[1] or f[0],
        "stratum": stratum,
        "offset_ms": ms(f[4]),            # system time vs. NTP time
        "rms_offset_ms": ms(f[6]),
        "freq_ppm": round(float(f[7]), 3),
        "skew_ppm": round(float(f[9]), 3),
        "root_delay_ms": ms(f[10]),
        "root_dispersion_ms": ms(f[11]),
        "max_error_ms": round((abs(offset) + root_disp + root_delay / 2) * 1000, 4),
        "leap": leap,
    }


def summary() -> str:
    t = tracking()
    if not t.get("available"):
        return f"n/a ({t.get('error', 'unknown')})"
    return (f"{'synced' if t['synced'] else 'NOT synced'} to {t['reference']} "
            f"(stratum {t['stratum']}): offset {t['offset_ms']:+.3f} ms, "
            f"rms {t['rms_offset_ms']:.3f} ms, max error ≤ {t['max_error_ms']:.3f} ms")


def peek() -> dict | None:
    """The last tracking() result at once (None: none yet), refreshed in the
    background when stale – for a frame loop, which mustn't wait for chronyc."""
    if not _LOCK.acquire(blocking=False):       # chronyc being asked now: the last answer
        return getattr(peek, "_last", None)
    try:
        fresh = bool(_CACHE) and time.monotonic() - _CACHE["_t"] < _TTL
        have = {k: v for k, v in _CACHE.items() if k != "_t"} if _CACHE else None
    finally:
        _LOCK.release()
    peek._last = have
    if not fresh and not getattr(peek, "_busy", False):
        peek._busy = True

        def run():
            try:
                tracking()
            finally:
                peek._busy = False
        threading.Thread(target=run, daemon=True).start()
    return have
