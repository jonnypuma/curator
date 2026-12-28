"""Movies saved with an edition their file does not have (Tools, Wrong editions).

Earlier versions took an edition from a name that does not say one:
- LIMITED in a release name is a limited cinema release, not a Limited Edition.
- Radarr keeps the folder of the first release when another file replaces it, so an Extended folder can hold the
  standard film.
- A title can open with an edition word: Uncut Gems.

The names are read right now (sources.classify_edition, probe.combined_release), but an edition that is already saved
stays. items() lists those, and fix() corrects the ones the user chose. Files and folders are never renamed.
"""
from __future__ import annotations

import logging
import os
import re

from curator.video import naming, probe, sources
from resonance import db

logger = logging.getLogger(__name__)

LIMITED = "Limited Edition"

_ROWS = """
    SELECT m.id, m.title, m.year, m.edition, m.path, m.folder, m.root, m.nfo_path, m.locked, m.locked_fields,
           f.id AS file_id, f.path AS file_path, f.edition AS file_edition
    FROM movies m JOIN video_files f ON f.id = m.file_id
    WHERE (COALESCE(m.edition, '') <> '' OR COALESCE(f.edition, '') <> '') AND NOT COALESCE(m.wanted, FALSE)
"""

_RESOLUTION = re.compile(r"\b(480|576|720|1080|1440|2160|4320)[pi]?\b", re.IGNORECASE)


def _named(file_name, folder_name):
    """The edition these names say today, or None. An {edition-...} tag was written on purpose and comes first."""
    tagged = (naming.parse_title(folder_name)["edition"] if folder_name else None) \
        or naming.parse_title(file_name, strip_ext=True)["edition"]
    return tagged or probe.combined_release(file_name, folder_name)["edition"]


def _another_release(file_name, folder_name):
    """True when the folder is clearly named after another release than the file: another resolution, or a release
    group the folder does not mention."""
    file_res, folder_res = _RESOLUTION.search(file_name), _RESOLUTION.search(folder_name)
    if file_res and folder_res and file_res.group(1) != folder_res.group(1):
        return True
    group = naming.release_group(file_name).lower()
    return bool(group) and group not in folder_name.lower()


def judge(file_name, folder_name, saved):
    """None when the saved edition may be right, else {"becomes", "reason", "sure"}.

    Only an edition one of the old rules explains is called wrong: one typed by hand, or from an .nfo and in no name,
    is left alone."""
    saved = sources.canonical_edition(saved)
    if not saved:
        return None
    named = _named(file_name, folder_name)
    if named == saved:
        return None
    names = [name for name in (file_name, folder_name) if name]
    if saved == LIMITED and any(sources.bare_limited(name) for name in names):
        return {"becomes": named, "reason": "limited", "sure": True}
    if any(sources.title_edition(name) == saved for name in names):
        return {"becomes": named, "reason": "title", "sure": True}
    if folder_name and sources.older_release_folder(file_name, folder_name):
        folder = sources.classify_edition(folder_name)
        plain = sources.PLAIN_ANNIVERSARY
        if folder and (saved == folder or (saved == plain and folder.endswith(plain))):
            return {"becomes": named, "reason": "folder", "sure": _another_release(file_name, folder_name)}
    return None


def _names(row):
    """(file name, name of the movie's own folder or ""). A movie straight in a library folder has no folder of its own."""
    folder = str(row.get("folder") or "").rstrip("/\\")
    own = folder and os.path.normpath(folder) != os.path.normpath(str(row.get("root") or "") or ".")
    return os.path.basename(str(row.get("file_path") or "")), os.path.basename(folder) if own else ""


def _wrong(row):
    return judge(*_names(row), row.get("edition") or row.get("file_edition"))


def _kept(row):
    return bool(row.get("locked")) or "edition" in (row.get("locked_fields") or [])


def items():
    """{"items": the movies to look at, "locked": how many more are left out because they are locked}."""
    found, locked = [], 0
    for row in db.fetchall(_ROWS + " ORDER BY lower(COALESCE(m.sort_title, m.title)), m.year NULLS LAST"):
        verdict = _wrong(row)
        if not verdict:
            continue
        if _kept(row):
            locked += 1
            continue
        file_name, folder_name = _names(row)
        found.append({"id": str(row["id"]), "title": row["title"], "year": row["year"], "file": file_name, "folder": folder_name,
                      "saved": sources.canonical_edition(row.get("edition") or row.get("file_edition")), **verdict})
    return {"items": found, "locked": locked}


def fix(ids):
    """Save the edition the names say, or none, for these movies. Each is judged again first, so a movie that was
    locked, edited or given another file since the list was read is skipped.

    The edition is not locked: a later file brings its own. Only when the old one stays in the .nfo (writing .nfo files
    on edit is off, or it could not be written) is it locked, or the next deep scan would read it back."""
    from curator.video import config, work_track
    from resonance import backup

    cfg = config.current()
    backup.snapshot_before("correcting editions", len(ids))
    rows = {str(row["id"]): row for row in db.fetchall(_ROWS + " AND m.id = ANY(%s::uuid[])", (list(ids),))}
    fixed, nfo_errors = [], []
    for movie_id in ids:
        work_track.step()
        row = rows.get(str(movie_id))
        verdict = _wrong(row) if row and not _kept(row) else None
        if not verdict:
            continue
        changed = db.fetchone(
            "UPDATE movies SET edition = %s, updated_at = NOW() WHERE id = %s AND NOT locked "
            "AND NOT ('edition' = ANY(COALESCE(locked_fields, ARRAY[]::text[]))) RETURNING id",
            (verdict["becomes"], movie_id),
        )
        if not changed:
            continue
        db.execute("UPDATE video_files SET edition = %s, updated_at = NOW() WHERE id = %s", (verdict["becomes"], row["file_id"]))
        logger.info("edition of %s (%s) corrected: %s -> %s (%s)", row["title"], row["year"],
                    row.get("edition") or row.get("file_edition"), verdict["becomes"] or "none", row["file_path"])
        fixed.append(str(movie_id))
        error = _write_nfo(movie_id, row, cfg)
        if error:
            nfo_errors.append(f"{row['title']}: {error}")
    return {"fixed": fixed, "skipped": len(ids) - len(fixed), "nfo_errors": nfo_errors}


def _write_nfo(movie_id, row, cfg):
    """Write the movie's .nfo without the old edition. Returns what went wrong, or None."""
    from curator.video import exports, store
    from resonance.errors import AppError

    error = None
    if cfg["write_on_edit"]:
        try:
            exports.write_movie(movie_id, cfg)
            return None
        except (OSError, AppError) as exc:
            error = str(exc)
    if row.get("nfo_path"):
        store.lock_fields("movie", movie_id, ["edition"])
    return error


def keep(ids):
    from curator.video import store

    for movie_id in ids:
        store.lock_fields("movie", movie_id, ["edition"])
    return len(ids)
