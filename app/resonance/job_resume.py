"""Jobs that run on a thread of their own continue after a restart, as scans do through the scan queue.

A job stores how to start it again in its row (work_jobs.resume, batch_jobs.resume): its kind, the list it works
through and its settings. A restart marks every running job interrupted (db._interrupt_restarted_jobs). restore()
then starts each of them again with what it had not finished: items[processed:], since a job's processed count is
the number of items it has finished. A job without a list starts over; those skip what is already done.

The music lookup keeps its state in memory and has no row, so it is kept in a file in the config folder instead.

Jobs that are not continued: a Kodi library scan (Kodi carries on by itself; Curator only waited for it), the video
preview for an open subtitle window, and entries that finish at once (a saved subtitle, an item sent to an ARR).
A Lidarr search is in the ARR queue, which runs it again by itself.
"""
import json
import logging
import os
import threading

logger = logging.getLogger(__name__)

_TABLES = ("work_jobs", "batch_jobs")
CONTINUED = "Interrupted by restart, continued in a new job"


def remember(job_id, kind, items=None, table="work_jobs", **args):
    """Store how to start this job again. Never fails the job."""
    if not job_id or table not in _TABLES:
        return
    try:
        from psycopg.types.json import Jsonb
        from resonance import db

        if db.pool is None:
            return
        payload = {"kind": kind, "items": list(items) if items is not None else None, "args": args}
        db.execute(f"UPDATE {table} SET resume = %s WHERE id = %s", (Jsonb(payload), str(job_id)))
    except Exception:
        logger.debug("could not store how to continue the %s job", kind, exc_info=True)


def remaining(payload, processed):
    """The items a job still had to do, or None for a job that starts over."""
    items = (payload or {}).get("items")
    if items is None:
        return None
    done = max(0, int(processed or 0))
    return list(items)[done:]


def restore():
    """Start every job the restart interrupted again, each once."""
    from resonance import db

    if db.pool is None:
        return
    for table in _TABLES:
        try:
            rows = db.fetchall(
                # RETURNING gives the row as it is after the update, so what is cleared is read in taken first.
                f"""
                WITH taken AS (
                    SELECT id, processed, resume FROM {table}
                    WHERE status = 'interrupted' AND resume IS NOT NULL
                    ORDER BY started_at
                    FOR UPDATE
                )
                UPDATE {table} SET resume = NULL FROM taken WHERE {table}.id = taken.id
                RETURNING taken.id::text AS id, taken.processed, taken.resume
                """
            )
        except Exception:
            logger.exception("could not read the interrupted jobs in %s", table)
            continue
        for row in rows or []:
            _continue(table, row)
    _restore_lookup()


def _continue(table, row):
    from resonance import db

    payload = dict(row.get("resume") or {})
    kind = payload.get("kind")
    starter = STARTERS.get(kind)
    if starter is None:
        logger.warning("no way to continue a %s job", kind)
        db.execute(f"UPDATE {table} SET message = %s WHERE id = %s",
                   ("Interrupted by restart, could not continue: how to start it again was not stored", row["id"]))
        return
    items = remaining(payload, row.get("processed"))
    if items is not None and not items:
        return
    try:
        starter(items, payload.get("args") or {})
    except Exception as exc:
        logger.exception("could not continue the interrupted %s job", kind)
        db.execute(f"UPDATE {table} SET message = %s WHERE id = %s",
                   (f"Interrupted by restart, could not continue: {exc}"[:300], row["id"]))
        return
    logger.info("continued the interrupted %s job%s", kind, f" with {len(items)} left" if items is not None else "")
    db.execute(f"UPDATE {table} SET message = %s WHERE id = %s", (CONTINUED, row["id"]))


# The music lookup (Match → Look up) has no row; it is kept in a file while it runs.

def _lookup_file():
    from resonance.paths import config_dir

    return os.path.join(config_dir(), "lookup-running.json")


def remember_lookup(album_ids, mode):
    try:
        from resonance.paths import atomic_write

        atomic_write(_lookup_file(), json.dumps({"album_ids": list(album_ids), "mode": mode}))
    except Exception:
        logger.debug("could not store the running lookup", exc_info=True)


def forget_lookup():
    try:
        os.remove(_lookup_file())
    except OSError:
        pass


def _restore_lookup():
    """A lookup's results live in memory, so an interrupted one looks every album up again."""
    try:
        with open(_lookup_file(), encoding="utf-8") as handle:
            saved = json.load(handle)
    except (OSError, ValueError):
        return
    forget_lookup()
    try:
        from resonance import batch

        batch.start_lookup(saved.get("album_ids") or [], saved.get("mode") or "review")
        logger.info("continued the interrupted lookup")
    except Exception:
        logger.exception("could not continue the interrupted lookup")


# How each kind starts again. items is what was left (or None), args what remember() stored.

def _in_thread(name, target, *args):
    threading.Thread(target=target, args=args, name=f"resume-{name}", daemon=True).start()


def _lyrics(items, args):
    from resonance import lyrics

    lyrics.start_download(album_ids=items)


def _album_art(items, args):
    from resonance import artwork

    artwork.start_missing(items)


def _artist_art(items, args):
    from resonance import artwork

    artwork.start_missing_artists(items)


def _bulk(items, args):
    from resonance import bulk

    bulk.start(args["action"], items, args.get("proposals"))


def _batch(items, args):
    from resonance import batch

    batch.start(items, args.get("options") or {})


def _audit(items, args):
    from resonance import audit

    _in_thread("audit", audit.check_tracks, items, args.get("message") or "Audit")


def _fingerprint(items, args):
    from resonance import duplicates

    duplicates.start_scan()


def _replaygain(items, args):
    from resonance import gain

    _in_thread("replaygain", gain.album_lines, args["album_id"])


def _imdb(items, args):
    from curator.video import imdb_data

    _in_thread("imdb", imdb_data.run, args.get("days") or imdb_data.DEFAULT_DAYS)


def _mv_download(items, args):
    from curator.video import mv_download

    mv_download.start(args["video_id"], args.get("artist"), args.get("title"), args.get("year"), args.get("root"))


def _sub_ocr(items, args):
    from curator.video import sub_ocr

    sub_ocr.start_ocr(args["path"], args.get("lang"))      # recognised lines are cached, so it goes on from there


def _sub_auto(items, args):
    from curator.video import sub_auto

    sub_auto.start(args["sub"], args["video"], args.get("mode") or "fine", args.get("penalty", 7))


def _split(items, args):
    """The file that was being split is left alone: the restart may have stopped it halfway."""
    from curator.video import split

    if items:
        logger.warning("episode split: not splitting episode %s again after the restart; check its folder", items[0][0])
    rest = [(item[0], item[1]) for item in items[1:]]
    if rest:
        split.start_many(rest)


STARTERS = {
    "missing-lyrics": _lyrics,
    "missing-art": _album_art,
    "missing-artist-art": _artist_art,
    "album-bulk": _bulk,
    "batch": _batch,
    "audit": _audit,
    "fingerprint": _fingerprint,
    "replaygain": _replaygain,
    "imdb_data": _imdb,
    "mv-download": _mv_download,
    "sub-ocr": _sub_ocr,
    "sub-auto": _sub_auto,
    "episode-split": _split,
}
