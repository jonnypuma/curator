"""The recycle bin: files and folders deleted from disk are moved aside first, so a delete can be undone.

A deleted item moves into `.curator-trash` at the top of the library folder it was in. That keeps it on the same
drive, so even a large file moves at once instead of being copied. Each item is listed in trash_items with the place it
came from. Restore puts it back; items older than the chosen number of days are deleted for good.

Scans skip the folder (its name starts with a dot), and marker files keep Kodi, Plex and Jellyfin out of it.
When the recycle bin is switched off, discard() deletes at once as before.
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
import uuid
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

FOLDER = ".curator-trash"
DEFAULT_DAYS = 30
# .nomedia (Kodi and Jellyfin), .plexignore (Plex), .ignore (Jellyfin and Emby) so no player lists the bin.
_MARKERS = {".nomedia": "", ".ignore": "", ".plexignore": "*\n"}
_lock = threading.Lock()
# Paths Curator deleted itself, with when. Radarr and Sonarr report such a file as deleted when they next look at the
# folder (Curator asks them to rescan after a delete); that webhook needs no scan (ingest).
RECENT_SECONDS = 3600
_recent = {}
_recent_lock = threading.Lock()


def _key(path):
    return os.path.normcase(os.path.normpath(str(path or ""))).rstrip("\\/")


def _remember(path):
    import time

    now = time.monotonic()
    with _recent_lock:
        for old in [key for key, at in _recent.items() if now - at > RECENT_SECONDS]:
            _recent.pop(old, None)
        _recent[_key(path)] = now


def discarded_recently(paths):
    """True when Curator deleted every one of these paths (or a folder holding it) in the last hour."""
    import time

    keys = [_key(path) for path in paths or [] if path]
    if not keys:
        return False
    now = time.monotonic()
    with _recent_lock:
        fresh = {key for key, at in _recent.items() if now - at <= RECENT_SECONDS}
    def covered(key):
        return any(key == done or key.startswith(done + "/") or key.startswith(done + "\\") for done in fresh)
    return all(covered(key) for key in keys)


def settings():
    """(on, days) from Settings, General. On by default, 30 days."""
    from resonance.settings import load

    cfg = load() or {}
    on = cfg.get("trash_enabled", True) is not False
    try:
        days = int(cfg.get("trash_days") or DEFAULT_DAYS)
    except (TypeError, ValueError):
        days = DEFAULT_DAYS
    return on, max(1, min(days, 365))


def library_roots():
    """Every mounted library folder: movies, TV, music videos, music, and the movie set folder."""
    from curator import folders
    from resonance.paths import music_roots

    roots = []
    for kind in ("movies", "tv", "musicvideos"):
        roots.extend(folders.mounted(kind))
    roots.extend(os.path.realpath(path) for path in music_roots())
    sets = folders.set_root()
    if sets:
        roots.append(sets)
    return list(dict.fromkeys(roots))


def root_for(path, roots=None):
    """The library folder that holds path (the longest one), or "" when none does."""
    real = os.path.realpath(path)
    best = ""
    for root in roots if roots is not None else library_roots():
        root = os.path.realpath(root)
        if real == root:
            continue
        if real.startswith(root.rstrip(os.sep) + os.sep) and len(root) > len(best):
            best = root
    return best


def _note(action, path, label, kind, detail):
    from resonance import history

    history.record(action, str(label or os.path.basename(str(path or ""))), kind or "", path, detail)


def _bin_folder(root):
    folder = os.path.join(root, FOLDER)
    os.makedirs(folder, exist_ok=True)
    for name, text in _MARKERS.items():
        marker = os.path.join(folder, name)
        if not os.path.exists(marker):
            try:
                with open(marker, "w", encoding="utf-8") as handle:
                    handle.write(text)
            except OSError:
                pass
    return folder


def _size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for folder, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


def in_bin(held, root):
    """True only for a path strictly inside a recycle bin folder: <library folder>/<bin>/<item>/... and, when the row
    names its library folder, inside that folder's bin. Deleting for good checks this first, so a wrong or damaged
    row can never point the delete at a library folder, a drive or anything else outside the bin."""
    text = str(held or "").strip()
    if not text:
        return False
    # The item itself may be a link; where it lives is what counts, so only its folder is resolved.
    text = text.rstrip("/\\")
    if not text or not os.path.basename(text):
        return False                    # a drive or the file system root
    real = os.path.join(os.path.realpath(os.path.dirname(text)), os.path.basename(text))
    parts = [part for part in real.replace("\\", "/").split("/") if part]
    if FOLDER not in parts or len(parts) - parts.index(FOLDER) < 2:
        return False                    # not in a bin, or the bin folder itself
    if root:
        bin_folder = os.path.realpath(os.path.join(root, FOLDER))
        if not real.startswith(bin_folder + os.sep):
            return False
    return True


def _remove_now(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def _reason(named):
    """Why this delete happens: the job that is running (history.why), else what the caller says."""
    from resonance import history

    return str(history.current_reason() or named or "").strip()[:300]


def discard(path, label="", kind="", reason=""):
    """Delete a file or folder: into the recycle bin when it is on, at once when it is off.

    Returns the trash row id, or "" when the item was deleted at once. A path outside every library folder (where
    there is no bin to put it in) is deleted at once too. Raises OSError like os.remove and shutil.rmtree do.
    """
    if not path or not os.path.lexists(path):
        return ""
    _remember(path)
    on, _days = settings()
    root = root_for(path) if on else ""
    if not on or not root:
        _remove_now(path)
        _note("deleted", path, label, kind, "Deleted at once" if not on else "Deleted at once: outside every library folder")
        return ""
    from resonance import db

    item_id = str(uuid.uuid4())
    original = os.path.realpath(path)
    is_dir = os.path.isdir(path)
    size = _size(path)
    relative = os.path.relpath(original, root)
    target = os.path.join(_bin_folder(root), item_id, relative)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        os.rename(path, target)
    except OSError:
        shutil.move(path, target)       # another drive inside the same library folder: copy, then remove
    db.execute(
        """
        INSERT INTO trash_items (id, original_path, trash_path, root, label, kind, is_dir, size_bytes, deleted_at, reason)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, LOCALTIMESTAMP, %s)
        """,
        (item_id, original, target, root,
         str(label or os.path.basename(path))[:300], str(kind or "")[:20], is_dir, size, _reason(reason)),
    )
    logger.info("moved to the recycle bin: %s", path)
    from resonance import history

    with history.why(_reason(reason)):          # the Activity history line carries the same reason
        _note("deleted", original, label, kind, "Moved to the recycle bin")
    return item_id


def items():
    """Everything in the bin, newest first, with the day it will be deleted for good."""
    from resonance import db

    purge_expired()
    _on, days = settings()
    rows = db.fetchall(
        """
        SELECT t.id::text AS id, t.original_path, t.trash_path, t.root, t.label, t.kind, t.is_dir, t.size_bytes,
               t.deleted_at,
               -- Items binned before the reason was kept: the Activity history line of that delete may still name it.
               COALESCE(NULLIF(t.reason, ''), (
                   SELECT h.reason FROM activity_history h
                   WHERE h.action = 'deleted' AND h.path = t.original_path AND h.reason <> ''
                     AND h.at BETWEEN t.deleted_at - interval '1 minute' AND t.deleted_at + interval '1 minute'
                   ORDER BY h.id DESC LIMIT 1), '') AS reason
        FROM trash_items t ORDER BY t.deleted_at DESC
        """
    )
    found = []
    for row in rows:
        row = dict(row)
        deleted = row.get("deleted_at")
        row["expires_at"] = (deleted + timedelta(days=days)).isoformat(timespec="seconds") if deleted else None
        row["deleted_at"] = deleted.isoformat(timespec="seconds") if deleted else None
        row["present"] = os.path.lexists(row.get("trash_path") or "")
        found.append(row)
    return found


def restore(ids, progress=None):
    """Move items back where they were. Returns (restored paths, errors). An item whose place is taken stays.
    progress(done) is called after each item."""
    from resonance import db

    restored, errors = [], []
    pending = [str(item) for item in ids or []]
    seen = set()
    while pending:
        item_id = pending.pop(0)
        if item_id in seen:
            continue
        seen.add(item_id)
        if progress:
            progress(len(seen))
        row = db.fetchone("SELECT * FROM trash_items WHERE id = %s", (str(item_id),))
        if not row:
            continue
        original, held = row["original_path"], row["trash_path"]
        name = os.path.basename(original)
        if not os.path.lexists(held):
            db.execute("DELETE FROM trash_items WHERE id = %s", (str(item_id),))
            errors.append(f"{name}: it is no longer in the recycle bin")
            continue
        if os.path.lexists(original):
            errors.append(f"{name}: something else is in its place now, so it was left in the recycle bin")
            continue
        try:
            os.makedirs(os.path.dirname(original), exist_ok=True)
            try:
                os.rename(held, original)
            except OSError:
                shutil.move(held, original)
        except OSError as exc:
            errors.append(f"{name}: {exc}")
            continue
        db.execute("DELETE FROM trash_items WHERE id = %s", (str(item_id),))
        _tidy(held, row["root"])
        restored.append(original)
        _note("restored", original, row.get("label"), row.get("kind"), "Back from the recycle bin")
        pending.extend(item for item in _sidecars_of(row) if item not in seen)
    return restored, errors


def _sidecars_of(row):
    """A music video goes to the bin with its .nfo, media info file and pictures as separate items, binned without a
    label in the same delete. Restoring the video brings them back too."""
    from resonance import db

    if row.get("kind") != "musicvideo" or not row.get("label"):
        return []
    stem = os.path.splitext(row["original_path"])[0]
    rows = db.fetchall(
        "SELECT id::text AS id, original_path FROM trash_items WHERE kind = 'musicvideo' AND label = '' "
        "AND id <> %s AND starts_with(original_path, %s) "
        "AND deleted_at BETWEEN %s - interval '10 minutes' AND %s + interval '10 minutes'",
        (str(row["id"]), stem, row["deleted_at"], row["deleted_at"]),
    )
    return [item["id"] for item in rows if item["original_path"][len(stem):len(stem) + 1] in (".", "-")]


def delete(ids=None, progress=None):
    """Delete items for good: these ids, or everything when ids is None. Returns how many went.
    progress(done) is called after each item."""
    from resonance import db

    if ids is None:
        rows = db.fetchall("SELECT * FROM trash_items")
    else:
        wanted = [str(item) for item in ids or []]
        rows = db.fetchall("SELECT * FROM trash_items WHERE id::text = ANY(%s)", (wanted,)) if wanted else []
    gone = 0
    for done, row in enumerate(rows, 1):
        if progress:
            progress(done)
        held = row["trash_path"]
        if not in_bin(held, row.get("root")):
            logger.error("recycle bin: %r is not inside a recycle bin folder, so it was not deleted", held)
            continue
        try:
            if os.path.lexists(held):
                _remove_now(held)
        except OSError as exc:
            logger.warning("could not empty %s from the recycle bin: %s", held, exc)
            continue
        db.execute("DELETE FROM trash_items WHERE id = %s", (row["id"],))
        _tidy(held, row["root"])
        gone += 1
        _note("purged", row.get("original_path") or held, row.get("label"), row.get("kind"), "Gone from the recycle bin")
    return gone


def free_space(root, needed_free):
    """Delete the oldest items of this library folder's bin for good until the drive has needed_free bytes free.

    Returns how many went. A file on another drive would not help, so only this folder's bin is touched."""
    from resonance import db, history

    gone = 0
    rows = db.fetchall("SELECT id::text AS id FROM trash_items WHERE root = %s ORDER BY deleted_at", (root,))
    with history.why("The drive was low on space"):
        for row in rows:
            if shutil.disk_usage(root).free >= needed_free:
                break
            gone += delete([row["id"]])
    return gone


def size_by_root():
    """{library folder: bytes in its bin}."""
    from resonance import db

    rows = db.fetchall("SELECT root, COALESCE(SUM(size_bytes), 0)::bigint AS n FROM trash_items GROUP BY root")
    return {row["root"]: int(row["n"] or 0) for row in rows}


def purge_expired():
    """Delete for good what has been in the bin longer than the chosen number of days. Never raises."""
    from resonance import db

    if not _lock.acquire(blocking=False):
        return 0
    try:
        _on, days = settings()
        cutoff = datetime.now() - timedelta(days=days)
        rows = db.fetchall("SELECT id::text AS id FROM trash_items WHERE deleted_at < %s", (cutoff,))
        if not rows:
            return 0
        from curator.video import work_track
        from resonance import history

        title = f"Deleting what was in the recycle bin longer than {days} days"
        track = work_track.Tracked("trash-purge", title, len(rows))
        try:
            with history.why(f"In the recycle bin longer than {days} days"):
                gone = delete([row["id"] for row in rows], lambda done: track.update(done, f"{title} ({done}/{len(rows)})"))
        except Exception as exc:
            track.finish("failed", f"{title}: {exc}")
            raise
        track.finish("completed", f"Deleted {_items(gone)} for good: in the recycle bin longer than {days} days", gone)
        return gone
    except Exception:
        logger.exception("could not empty old items from the recycle bin")
        return 0
    finally:
        _lock.release()


def _items(count):
    return f"{count} item{'' if count == 1 else 's'}"


# Restore, Delete and Empty run in the background as a job in the Jobs panel: emptying a large bin takes long, and a
# request that waits for it gets no answer. One runs at a time; the recycle bin window asks work_state() how it went.
WORK_TITLES = {"empty": "Emptying the recycle bin", "delete": "Deleting from the recycle bin for good",
               "restore": "Restoring from the recycle bin"}
_work_lock = threading.Lock()
_work = {"status": "idle", "job": 0}


def work_state():
    with _work_lock:
        return dict(_work)


def start_work(action, ids=None):
    """Start a restore, delete or empty in the background. Returns {"job": number, "total": items}."""
    from resonance import db
    from resonance.errors import AppError

    if action not in WORK_TITLES:
        raise AppError(f"Unknown recycle bin action: {action}", 400)
    if action == "empty":
        row = db.fetchone("SELECT COUNT(*) AS n FROM trash_items")
        ids, total = None, int((row or {}).get("n") or 0)
    else:
        ids = [str(item) for item in ids or []]
        total = len(ids)
    with _work_lock:
        if _work.get("status") == "running":
            raise AppError("The recycle bin is still busy with the last job (see Jobs). Try again when it is done.", 409)
        job = int(_work.get("job") or 0) + 1
        _work.clear()
        _work.update(status="running", job=job, action=action, processed=0, total=total,
                     message=WORK_TITLES[action], result=None)
    threading.Thread(target=_run_work, args=(job, action, ids), name="recycle-bin-job", daemon=True).start()
    return {"job": job, "total": total}


def _run_work(job, action, ids):
    from curator.video import work_track
    from resonance import db

    title = WORK_TITLES[action]
    track = work_track.Tracked(f"trash-{action}", title, _work["total"])

    def progress(done):
        with _work_lock:
            _work["processed"] = done
            _work["total"] = total = max(int(_work["total"] or 0), done)
            _work["message"] = f"{title} ({done}/{total})"
            text = _work["message"]
        track.update(done, text)

    try:
        with _lock:                     # the timer's purge of old items waits for this
            if action == "restore":
                restored, errors = restore(ids, progress)
                queued = 0
                if restored:
                    try:
                        from curator import ingest

                        queued = ingest.queue_restored(restored)
                    except Exception as exc:
                        errors = [*errors, f"Restored, but the scan was not started: {exc}"]
                result = {"restored": restored, "errors": errors, "queued": queued}
                message = f"Restored {_items(len(restored))}" + (f", {len(errors)} not" if errors else "")
            else:
                deleted = delete(ids, progress)
                if ids is None:
                    left = []
                    stuck = int((db.fetchone("SELECT COUNT(*) AS n FROM trash_items") or {}).get("n") or 0)
                else:
                    left = [row["id"] for row in db.fetchall(
                        "SELECT id::text AS id FROM trash_items WHERE id::text = ANY(%s)", (ids,))] if deleted < len(ids) else []
                    stuck = len(left)
                result = {"deleted": deleted, "left": left}
                message = f"Deleted {_items(deleted)} for good" + (f"; {_items(stuck)} could not be deleted" if stuck else "")
        status = "done"
    except Exception as exc:
        logger.exception("recycle bin job failed")
        result, message, status = None, f"{title}: {exc}", "failed"
    with _work_lock:
        if _work.get("job") == job:
            _work.update(status=status, message=message, result=result)
        processed = _work.get("processed", 0)
    track.finish("completed" if status == "done" else "failed", message, processed)


_timer = {"thread": None}
CHECK_HOURS = 6


def start_timer():
    """Empty expired items now and every few hours, in the background."""
    if _timer["thread"] and _timer["thread"].is_alive():
        return

    def loop():
        stop = threading.Event()
        while True:
            purge_expired()
            stop.wait(CHECK_HOURS * 3600)

    _timer["thread"] = threading.Thread(target=loop, name="recycle-bin", daemon=True)
    _timer["thread"].start()


def _tidy(held, root):
    """Remove the item's own bin folder once it is empty. The bin folder and its markers stay."""
    bin_folder = os.path.join(root or "", FOLDER)
    folder = os.path.dirname(held)
    while folder and os.path.realpath(folder) != os.path.realpath(bin_folder) and folder.startswith(bin_folder):
        try:
            os.rmdir(folder)
        except OSError:
            return
        folder = os.path.dirname(folder)
