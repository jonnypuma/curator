"""The real aspect ratio of a movie: the shape of the picture without black bars.

Kodi's stream details give the encoded frame, so a 2.39 film encoded in 16:9 with bars reads 1.78. ffmpeg's cropdetect
looks at about 15 short stretches between 10% and 90% of the running time; the most common crop wins (a dark scene,
a logo or subtitles in the bars must not), and a second ratio that fills a real share of the film (IMAX releases that
switch between 1.90 and 2.39) is kept as the alternative. The sample aspect ratio is applied, so an anamorphic DVD
comes out right.

Results live in video_aspect, keyed by path and valid while the size and modification time match, so a sidecar
rewrite keeps them and a replaced file is measured again. mediainfo_xml writes them into <name>.cmm_mediainfo.xml as
real_aspect, real_aspect_alt, crop_width and crop_height.

A scan measures every file it probes (a new or changed file, and every file in a deep scan), as part of the probe, so
the sidecar it writes has the ratio. Files that were in the library before this existed are not probed again by an
ordinary scan; a background pass measures those, movies first and newest first, one at a time at low priority, and
waits while a scan runs. Settings, Movies and Settings, TV each have a Measure the real aspect ratio box.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
from collections import Counter

logger = logging.getLogger(__name__)

SAMPLES = 15
SAMPLE_SECONDS = 2
FIRST, LAST = 0.10, 0.90
# cropdetect's black threshold as a share of the pixel range, so 8-bit, 10-bit and HDR are alike (24 of 255).
LIMIT = 0.094
ALT_SHARE = 0.15            # a second ratio must fill this share of the good samples
ALT_APART = 0.05            # and differ this much from the main ratio
MIN_SAMPLES = 3
BUCKET = 8                  # crops within 8 pixels count as the same
SAMPLE_TIMEOUT = 180
START_DELAY_SECONDS = 300
IDLE_SECONDS = 3600
BUSY_SECONDS = 600
SCAN_WAIT_SECONDS = 30      # while a scan runs, the pass looks again this often (and stays one job)
BATCH = 25

_CROP = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")
_timer = {"thread": None}


def _low_priority():
    if hasattr(os, "nice"):
        try:
            os.nice(19)
        except OSError:
            pass


def _run(args, timeout):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, errors="replace",
                          preexec_fn=_low_priority if os.name == "posix" else None)


def _stream(path):
    """(width, height, sample aspect ratio, duration seconds) of the first video stream."""
    out = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                "stream=width,height,sample_aspect_ratio:format=duration", "-of", "json", path], 60).stdout
    data = json.loads(out or "{}")
    stream = (data.get("streams") or [{}])[0]
    sar = 1.0
    text = str(stream.get("sample_aspect_ratio") or "")
    if ":" in text:
        top, bottom = text.split(":", 1)
        try:
            if float(top) > 0 and float(bottom) > 0:
                sar = float(top) / float(bottom)
        except ValueError:
            pass
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    return int(stream.get("width") or 0), int(stream.get("height") or 0), sar, duration


def sample_times(duration, count=SAMPLES):
    if duration <= 0:
        return []
    if count == 1:
        return [duration / 2]
    return [round(duration * (FIRST + (LAST - FIRST) * index / (count - 1)), 2) for index in range(count)]


def _crop_at(path, seconds):
    """The crop cropdetect settles on in a short stretch from this point, or None."""
    args = ["ffmpeg", "-hide_banner", "-nostats", "-ss", str(seconds), "-i", path, "-t", str(SAMPLE_SECONDS),
            "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", f"cropdetect=limit={LIMIT}:round=2:reset=0", "-f", "null", "-"]
    try:
        found = _CROP.findall(_run(args, SAMPLE_TIMEOUT).stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if not found:
        return None
    width, height, _x, _y = (int(value) for value in found[-1])
    return width, height


def summarise(crops, frame_width, frame_height, sar=1.0):
    """Turn the crops of the samples into the result. Samples that are nearly all black are left out; the most common
    crop is the picture, and a second ratio that fills ALT_SHARE of the samples is the alternative."""
    good = [(w, h) for w, h in crops if w >= frame_width * 0.25 and h >= frame_height * 0.25]
    if len(good) < MIN_SAMPLES:
        return None
    buckets = Counter((round(w / BUCKET), round(h / BUCKET)) for w, h in good)

    def actual(bucket):
        # The largest crop seen in the bucket: cropdetect's box only grows within a sample.
        return max((pair for pair in good if (round(pair[0] / BUCKET), round(pair[1] / BUCKET)) == bucket),
                   key=lambda pair: pair[0] * pair[1])

    def ratio(pair):
        return pair[0] * sar / pair[1]

    ranked = buckets.most_common()
    width, height = actual(ranked[0][0])
    main = ratio((width, height))
    result = {"real_aspect": round(main, 2), "crop_width": int(round(width * sar)), "crop_height": int(height),
              "samples": len(good), "real_aspect_alt": None}
    for bucket, count in ranked[1:]:
        other = ratio(actual(bucket))
        if count / len(good) >= ALT_SHARE and abs(other - main) >= ALT_APART:
            result["real_aspect_alt"] = round(other, 2)
            break
    return result


def measure(path):
    """Measure one video. Returns the result dict, or raises ValueError with the reason."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise ValueError("ffmpeg is not installed")
    frame_width, frame_height, sar, duration = _stream(path)
    if not frame_width or not frame_height:
        raise ValueError("no video stream")
    if duration < 60:
        raise ValueError("too short to measure")
    crops = [crop for crop in (_crop_at(path, seconds) for seconds in sample_times(duration)) if crop]
    result = summarise(crops, frame_width, frame_height, sar)
    if not result:
        raise ValueError("too few pictures that are not black")
    return result


# Stored results


def known(path, size=None):
    """The stored result for this file while it is the same file (size and modification time), else None."""
    from resonance import db

    row = db.fetchone("SELECT * FROM video_aspect WHERE path = %s", (path,))
    if not row or row.get("error") or row.get("real_aspect") is None:
        return None
    if size is not None and int(row.get("size_bytes") or 0) != int(size or 0):
        return None
    try:
        if row.get("mtime") is not None and abs(float(row["mtime"]) - os.path.getmtime(path)) > 1:
            return None
    except OSError:
        pass
    return row


def _save(path, size, mtime, result=None, error=None):
    from resonance import db

    result = result or {}
    db.execute(
        """
        INSERT INTO video_aspect (path, size_bytes, mtime, real_aspect, real_aspect_alt, crop_width, crop_height,
                                  samples, error, measured_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
        ON CONFLICT (path) DO UPDATE SET size_bytes = EXCLUDED.size_bytes, mtime = EXCLUDED.mtime,
            real_aspect = EXCLUDED.real_aspect, real_aspect_alt = EXCLUDED.real_aspect_alt,
            crop_width = EXCLUDED.crop_width, crop_height = EXCLUDED.crop_height, samples = EXCLUDED.samples,
            error = EXCLUDED.error, measured_at = NOW(), user_set = FALSE
        -- A value typed in the Edit window stays until the file is replaced.
        WHERE NOT COALESCE(video_aspect.user_set, FALSE)
           OR video_aspect.size_bytes IS DISTINCT FROM EXCLUDED.size_bytes OR video_aspect.mtime IS DISTINCT FROM EXCLUDED.mtime
        """,
        (path, size, mtime, result.get("real_aspect"), result.get("real_aspect_alt"), result.get("crop_width"),
         result.get("crop_height"), result.get("samples"), (error or None) and str(error)[:300]),
    )


_WAITING = """
    FROM video_files f LEFT JOIN video_aspect a ON a.path = f.path
    WHERE f.media_kind = ANY(%s) AND f.probe_error IS NULL AND COALESCE(f.duration_seconds, 0) > 0
      AND (a.path IS NULL OR a.size_bytes IS DISTINCT FROM f.size_bytes OR a.mtime IS DISTINCT FROM f.mtime
           OR a.measured_at IS NULL)
"""


def _kinds():
    return [kind for kind in ("movie", "episode") if enabled(kind)]


def waiting(limit=BATCH):
    """Files not measured yet (or changed since): movies before episodes, newest first."""
    from resonance import db

    return db.fetchall(f"SELECT f.path, f.size_bytes, f.mtime, f.media_kind {_WAITING} "
                       "ORDER BY f.media_kind = 'movie' DESC, f.created_at DESC NULLS LAST LIMIT %s", (_kinds(), limit))


def waiting_count():
    from resonance import db

    kinds = _kinds()
    if not kinds:
        return 0
    row = db.fetchone(f"SELECT COUNT(*) AS n {_WAITING}", (kinds,))
    return int((row or {}).get("n") or 0)


def measure_and_store(path, size, mtime):
    """Measure a file a scan has just probed and store the answer, before the scan writes its sidecar. Never raises:
    a file that cannot be measured is remembered with the reason. True when it was measured."""
    try:
        result = measure(path)
    except Exception as exc:
        try:
            _save(path, size, mtime, error=str(exc))
        except Exception:
            logger.debug("could not store why %s was not measured", path, exc_info=True)
        logger.info("real aspect ratio of %s not measured: %s", path, exc)
        return False
    try:
        _save(path, size, mtime, result)
    except Exception:
        logger.warning("could not store the real aspect ratio of %s", path, exc_info=True)
        return False
    return True


def wanted_in_probe(path, size, kind, deep):
    """True when a probe of this file should measure it: the setting is on for its kind, and it is not measured yet
    (a deep scan measures again)."""
    if not enabled(kind):
        return False
    try:
        row = known(path, size)
    except Exception:
        return False
    if row is None or row.get("measured_at") is None:
        return True
    return deep and not row.get("user_set")


# Set by hand in the Edit window of a movie or episode


def parse(value):
    """A ratio as typed: 2.39, 2.39:1, 16:9 or 1,85. None for blank. Raises ValueError for anything else."""
    text = str(value if value is not None else "").strip().replace(",", ".")
    if not text:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[:x/]\s*(\d+(?:\.\d+)?)", text)
    number = float(match.group(1)) / float(match.group(2)) if match and float(match.group(2)) else None
    if number is None:
        try:
            number = float(text)
        except ValueError:
            raise ValueError("The aspect ratio looks like 2.39, 2.39:1 or 16:9") from None
    if not 0.5 <= number <= 5:
        raise ValueError("The aspect ratio must be between 0.5 and 5")
    return round(number, 2)


def for_file(path, size):
    """What the Edit window and the details show: the ratio, the second ratio and whether it was typed in."""
    row = known(path, size) if path else None
    if not row:
        return {"real_aspect": None, "real_aspect_alt": None, "real_aspect_by_hand": False}
    alt = row.get("real_aspect_alt")
    return {"real_aspect": float(row["real_aspect"]), "real_aspect_alt": float(alt) if alt is not None else None,
            "real_aspect_by_hand": bool(row.get("user_set"))}


def set_by_hand(path, size, mtime, kind, aspect=..., alt=...):
    """Store a ratio typed in the Edit window and put it into the sidecar. A blank ratio forgets the value, and the
    file is measured again. ... leaves that one as it is."""
    from curator.video import mediainfo_xml
    from resonance import db

    row = known(path, size) or {}
    aspect = row.get("real_aspect") if aspect is ... else aspect
    alt = row.get("real_aspect_alt") if alt is ... else alt
    if aspect is None:
        db.execute("DELETE FROM video_aspect WHERE path = %s", (path,))
        mediainfo_xml.put_aspect(path, size, kind, None)
        return None
    same = row and row.get("real_aspect") is not None and float(row["real_aspect"]) == float(aspect)
    result = {"real_aspect": float(aspect), "real_aspect_alt": float(alt) if alt is not None else None,
              # The measured picture only describes the ratio it was measured as.
              "crop_width": row.get("crop_width") if same else None, "crop_height": row.get("crop_height") if same else None}
    db.execute(
        """
        INSERT INTO video_aspect (path, size_bytes, mtime, real_aspect, real_aspect_alt, crop_width, crop_height,
                                  samples, error, measured_at, user_set)
        VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, NULL, NOW(), TRUE)
        ON CONFLICT (path) DO UPDATE SET size_bytes = EXCLUDED.size_bytes, mtime = EXCLUDED.mtime,
            real_aspect = EXCLUDED.real_aspect, real_aspect_alt = EXCLUDED.real_aspect_alt,
            crop_width = EXCLUDED.crop_width, crop_height = EXCLUDED.crop_height, error = NULL,
            measured_at = NOW(), user_set = TRUE
        """,
        (path, size, mtime, result["real_aspect"], result["real_aspect_alt"], result["crop_width"], result["crop_height"]),
    )
    mediainfo_xml.put_aspect(path, size, kind, result)
    return result


def set_locked(path, size, mtime, kind, locked):
    """The padlock in the Edit window. Locked keeps the value as it is; unlocked lets the next measurement replace it
    (the background pass measures the file again, the value stays until then)."""
    from resonance import db

    if locked:
        row = known(path, size)
        if row:
            db.execute("UPDATE video_aspect SET user_set = TRUE WHERE path = %s", (path,))
        return bool(row)
    db.execute("UPDATE video_aspect SET user_set = FALSE, measured_at = NULL WHERE path = %s", (path,))
    return True


def measure_file(row):
    """Measure one video_files row, store the answer and put it into the sidecar. True when it was measured."""
    from curator.video import mediainfo_xml

    path = row["path"]
    if not os.path.isfile(path):
        _save(path, row.get("size_bytes"), row.get("mtime"), error="file not found")
        return False
    try:
        result = measure(path)
    except (ValueError, OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        _save(path, row.get("size_bytes"), row.get("mtime"), error=str(exc))
        logger.info("real aspect ratio of %s not measured: %s", path, exc)
        return False
    _save(path, row.get("size_bytes"), row.get("mtime"), result)
    alt = (result or {}).get("real_aspect_alt")
    logger.info("real aspect ratio of %s: %s%s", path, (result or {}).get("real_aspect"), f" and {alt}" if alt else "")
    try:
        mediainfo_xml.put_aspect(path, row.get("size_bytes"), row.get("media_kind") or "movie", result)
    except OSError as exc:
        logger.warning("could not add the real aspect ratio to the sidecar of %s: %s", path, exc)
    return True


def enabled(kind=None):
    """Settings, Movies and Settings, TV: Measure the real aspect ratio. kind None: either."""
    from curator.video import config

    cfg = config.current()
    movies = bool(cfg.get("measure_real_aspect_movies", True))
    tv = bool(cfg.get("measure_real_aspect_tv", True))
    return movies if kind == "movie" else tv if kind == "episode" else movies or tv


def _busy():
    try:
        from resonance import scan_queue

        return scan_queue.busy()
    except Exception:
        return False


def _wait_for_scans(stop, track, done, total, title):
    """Hold the pass while a scan runs: the scan measures its own files. False when it should end instead."""
    shown = False
    while _busy():
        if (stop and stop.is_set()) or not enabled():
            return False
        if not shown:
            track.update(done, f"{title} ({done}/{total}), waiting for a scan to finish", force=True)
            shown = True
        (stop or threading.Event()).wait(SCAN_WAIT_SECONDS)
    return True


def run_pass(stop=None):
    """Measure what is waiting, as one job in the Jobs panel, until nothing is left or the setting is switched off.
    A scan only holds the pass (it measures its own files), so one job carries the whole backlog. Returns how many
    files were measured."""
    from curator.video import work_track

    total = waiting_count()
    if not total:
        return 0
    title = f"Measuring the real aspect ratio of {total} video{'' if total == 1 else 's'}"
    track = work_track.Tracked("real-aspect", title, total)
    done = measured = 0
    status, why = "completed", ""
    try:
        while True:
            rows = waiting()
            if not rows:
                break
            for row in rows:
                if (stop and stop.is_set()) or not enabled() or not _wait_for_scans(stop, track, done, total, title):
                    status, why = "cancelled", "stopped: the setting was switched off"
                    raise StopIteration
                # The job names the file being measured, so the Jobs panel shows what it is doing.
                track.update(done, f"{title} ({done}/{total}): {os.path.basename(row['path'])}", force=True)
                measured += 1 if measure_file(row) else 0
                done += 1
    except StopIteration:
        pass
    except Exception as exc:
        logger.exception("the real aspect ratio pass failed")
        status, why = "failed", str(exc)
    message = f"Measured the real aspect ratio of {measured} of {done} videos" + (f"; {why}" if why else "")
    track.finish(status, message, done)
    return measured


def start_timer():
    """Measure what scans did not (files from before this existed) in the background: after start-up, then hourly."""
    if _timer["thread"] and _timer["thread"].is_alive():
        return

    def loop():
        stop = threading.Event()
        stop.wait(START_DELAY_SECONDS)
        while True:
            pause = IDLE_SECONDS
            try:
                if not enabled():
                    pause = IDLE_SECONDS
                elif _busy():
                    pause = BUSY_SECONDS
                elif waiting_count():
                    run_pass()
                    pause = BUSY_SECONDS if waiting_count() else IDLE_SECONDS
            except Exception:
                logger.exception("the real aspect ratio timer failed")
            stop.wait(pause)

    _timer["thread"] = threading.Thread(target=loop, name="real-aspect", daemon=True)
    _timer["thread"].start()
