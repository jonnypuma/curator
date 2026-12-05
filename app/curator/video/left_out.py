"""Files a scan left out of the library because they are too short to be a film or an episode.

The scan notes each one here, so the Left out window (Tools) can list them, and Add anyway can let one in: a short
film is a real film. A file let in is remembered, so later scans add it and keep it. Nothing here touches a file.
"""
from __future__ import annotations

import logging
import os

from resonance import db

logger = logging.getLogger(__name__)


def allowed(paths):
    """True when one of these files was let in with Add anyway."""
    paths = [str(path) for path in paths or [] if path]
    if not paths:
        return False
    row = db.fetchone("SELECT 1 AS yes FROM left_out_files WHERE path = ANY(%s) AND allowed LIMIT 1", (paths,))
    return bool(row)


def note(path, kind, seconds):
    """Remember a file the scan left out. Never raises: the list is a convenience, the scan must go on."""
    try:
        db.execute(
            """
            INSERT INTO left_out_files (path, kind, seconds) VALUES (%s, %s, %s)
            ON CONFLICT (path) DO UPDATE SET kind = EXCLUDED.kind, seconds = EXCLUDED.seconds, noted_at = LOCALTIMESTAMP
            """,
            (str(path), "episode" if kind == "episode" else "movie", int(seconds or 0)),
        )
    except Exception:
        logger.info("could not note the left-out file %s", path, exc_info=True)


def items():
    """The files still left out, newest first. A file that is gone from disk is dropped from the list."""
    rows = db.fetchall("SELECT path, kind, seconds, noted_at FROM left_out_files WHERE NOT allowed ORDER BY noted_at DESC")
    found, gone = [], []
    for row in rows:
        if not os.path.exists(row["path"]):
            gone.append(row["path"])
            continue
        try:
            size = os.path.getsize(row["path"])
        except OSError:
            size = 0
        found.append({"path": row["path"], "name": os.path.basename(row["path"]), "kind": row["kind"],
                      "seconds": int(row["seconds"] or 0), "size_bytes": size,
                      "noted_at": row["noted_at"].isoformat(timespec="seconds") if row.get("noted_at") else None})
    if gone:
        db.execute("DELETE FROM left_out_files WHERE path = ANY(%s)", (gone,))
    return found


def _root_for(path, kind):
    from curator import folders

    roots = folders.mounted("tv" if kind == "episode" else "movies")
    inside = [root for root in roots if str(path).startswith(root.rstrip("/\\") + os.sep) or str(path).startswith(root.rstrip("/") + "/")]
    return max(inside, key=len) if inside else None


def scan_target(path, kind):
    """(root, folder to scan) for a file: the movie's folder, or the show's folder (the first one under the library
    folder). A file directly in the library folder scans that folder."""
    root = _root_for(path, kind)
    if not root:
        return None, None
    folder = os.path.dirname(path)
    if kind == "episode":
        relative = os.path.relpath(folder, root)
        first = relative.split(os.sep)[0] if relative not in (".", "") else ""
        return root, os.path.join(root, first) if first else root
    return root, folder


def allow(paths):
    """Let these files in and scan their folders, so they are added now. Returns (how many were let in, scans queued)."""
    wanted = [str(path) for path in paths or [] if path]
    if not wanted:
        return 0, 0
    rows = db.fetchall("UPDATE left_out_files SET allowed = TRUE WHERE path = ANY(%s) AND NOT allowed RETURNING path, kind",
                       (wanted,))
    from resonance import scan_queue

    queued, seen = 0, set()
    for row in rows:
        kind = row["kind"]
        root, target = scan_target(row["path"], kind)
        if not root or (kind, target) in seen:
            continue
        seen.add((kind, target))
        try:
            scan_queue.submit({
                "media": "tv" if kind == "episode" else "movies", "mode": "incremental", "kind": "library",
                "roots": [root], "targets": [target], "label": f"Add {os.path.basename(row['path'])} (was left out)",
            })
            queued += 1
        except Exception:
            logger.exception("could not queue the scan for %s", row["path"])
    return len(rows), queued
