"""How long a running job still needs, from the pace of its last few minutes.

The pace is measured here and not from started_at: an incremental scan runs through unchanged folders in seconds and
then meets the ones that need work, and a job that continues after a restart starts with part of it done."""
from __future__ import annotations

import threading
import time

WINDOW = 600            # seconds of history the pace is taken from
LEAST_SECONDS = 20      # say nothing before this much has been watched
LEAST_ITEMS = 2         # and this many items were finished in it
_KEEP = 200             # samples per job
_JOBS = 100             # jobs remembered

_lock = threading.Lock()
_seen = {}              # key -> {"total", "samples": [(when, processed)]}


def note(key, processed, total=None, now=None):
    """Remember how far a job is. Another total, or a count that went back, is a new step and starts the measuring
    again. Without a total (the caller does not know it) the one noted before, or later, holds."""
    now = time.monotonic() if now is None else now
    processed = int(processed or 0)
    with _lock:
        entry = _seen.get(key)
        if entry and (total is None or entry["total"] is None):
            entry["total"] = total = total or entry["total"]
        if not entry or entry["total"] != total or processed < entry["samples"][-1][1]:
            _seen.pop(key, None)
            while len(_seen) >= _JOBS:
                _seen.pop(next(iter(_seen)))
            _seen[key] = {"total": total, "samples": [(now, processed)]}
            return
        samples = entry["samples"]
        if processed == samples[-1][1]:
            return
        if len(samples) > 1 and now - samples[-2][0] < WINDOW / _KEEP:
            samples[-1] = (now, processed)          # many quick items: one sample for a few seconds is enough
        else:
            samples.append((now, processed))
        # Older history goes, but never the last ten samples: a job may take minutes for one item.
        while len(samples) > 10 and now - samples[1][0] > WINDOW:
            samples.pop(0)


def seconds_left(key, now=None):
    """Seconds until the job is done at its present pace, or None while that is not known."""
    now = time.monotonic() if now is None else now
    with _lock:
        entry = _seen.get(key)
        if not entry:
            return None
        first, last, total = entry["samples"][0], entry["samples"][-1], entry["total"] or 0
    done, spent = last[1] - first[1], now - first[0]
    left = total - last[1]
    if left <= 0 or done < LEAST_ITEMS or spent < LEAST_SECONDS:
        return None
    return int(left * spent / done)


def stamp(job, key):
    """Add seconds_left to a job on its way to the page. Only a running job that counts its items gets one."""
    if not isinstance(job, dict) or job.get("status") not in ("running", "loading", "applying") or not job.get("total"):
        return job
    note(key, job.get("processed"), job.get("total"))
    left = seconds_left(key)
    if left is not None:
        job["seconds_left"] = left
    return job
