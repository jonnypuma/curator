"""One album whose tracks ended up in several folders, and putting it back into one.

A folder pattern that uses a value which differs from track to track (the bitrate of a VBR file, the track artist of
a compilation) files each track of an album in a folder of its own. Every folder is then read as an album, and since
they are the same release they show as duplicates of each other. They are not copies: each holds other tracks.

A split album is a set of sibling folders under one artist that are the same release (the same MusicBrainz release,
or the same title and year when it is not matched) and that share no track position. Combining moves every file
into the folder that holds the most tracks, hands the track rows to that album and removes the emptied folders. A
file whose name is already there is never overwritten.
"""
from __future__ import annotations

import logging
import os
import shutil

from resonance import db
from resonance.errors import AppError
from resonance.fields import norm_name

logger = logging.getLogger(__name__)

_ROWS_SQL = """
    SELECT al.id::text AS id, al.artist_id::text AS artist_id, ar.name AS artist, al.title, al.path, al.release_year,
           al.musicbrainz_release_id::text AS release, COALESCE(al.locked, FALSE) AS locked,
           COALESCE(al.gap_expected, 0) AS expected,
           count(t.id)::int AS tracks,
           array_agg(COALESCE(t.disc_number, 1) * 1000 + COALESCE(t.track_number, 0)) AS positions,
           min(t.bitrate) AS low, max(t.bitrate) AS high, max(upper(t.file_format)) AS format
    FROM albums al JOIN artists ar ON ar.id = al.artist_id JOIN tracks t ON t.album_id = al.id
    {where}
    GROUP BY al.id, ar.name
"""


def _parent(path):
    return os.path.dirname(os.path.normpath(str(path or "")))


def _key(row):
    release = row.get("release")
    what = ("r", release) if release else ("t", norm_name(row.get("title")), row.get("release_year"))
    return (row.get("artist_id"), _parent(row.get("path")), what)


def is_split(rows):
    """True when these album rows are parts of one album: two or more folders, and no track position in two of them.
    A position of 0 (no track number) cannot be told apart, so two folders with such a track are not called a split."""
    if len(rows) < 2:
        return False
    seen = set()
    for row in rows:
        positions = [int(item) for item in row.get("positions") or []]
        if len(set(positions)) != len(positions):
            return False                      # the same position twice inside one folder: not a tidy part
        for position in positions:
            if position % 1000 == 0 or position in seen:
                return False
            seen.add(position)
    return True


def missing_positions(rows, expected):
    """The track numbers of a one-disc release that none of the folders has, as text ("3, 7"). Empty when the
    count is not known, when everything is there, or when there are several discs (numbers repeat per disc)."""
    if not expected:
        return ""
    positions = [int(item) for row in rows for item in row.get("positions") or []]
    if {position // 1000 for position in positions} != {1}:
        return ""
    have = {position % 1000 for position in positions}
    lacking = [str(number) for number in range(1, int(expected) + 1) if number not in have]
    return ", ".join(lacking[:30]) + (" …" if len(lacking) > 30 else "")


def names_alike(paths):
    """True when the folder names are the same once every number is taken out of them."""
    import re

    names = {re.sub(r"\d+", "", os.path.basename(os.path.normpath(str(path or "")))).casefold().strip() for path in paths}
    return len(names) == 1


def where(row):
    """Which part of the release a folder holds: "disc 2 · tracks 1 to 11", "track 2"."""
    by_disc = {}
    for position in sorted(int(item) for item in row.get("positions") or []):
        by_disc.setdefault(position // 1000, []).append(position % 1000)
    parts = []
    for disc, numbers in sorted(by_disc.items()):
        run = numbers == list(range(numbers[0], numbers[-1] + 1))
        if len(numbers) == 1:
            text = f"track {numbers[0]}"
        elif run:
            text = f"tracks {numbers[0]} to {numbers[-1]}"
        else:
            text = "tracks " + ", ".join(str(number) for number in numbers[:12]) + (" …" if len(numbers) > 12 else "")
        parts.append(f"disc {disc} · {text}" if len(by_disc) > 1 or disc != 1 else text)
    return "; ".join(parts)


def tag_totals(album_ids):
    """(album id, disc) -> the track total the files' own tags give for that disc ("3/12" in the track number)."""
    if not album_ids:
        return {}
    rows = db.fetchall(
        """
        SELECT album_id::text AS id, COALESCE(disc_number, 1) AS disc,
               max(NULLIF(regexp_replace(split_part(COALESCE(tags->>'tracknumber', ''), '/', 2), '[^0-9]', '', 'g'), '')::int) AS total
        FROM tracks WHERE album_id = ANY(%s::uuid[]) GROUP BY album_id, COALESCE(disc_number, 1)
        """,
        (list(album_ids),),
    )
    return {(row["id"], int(row["disc"])): int(row["total"]) for row in rows if row.get("total")}


def expected_from_tags(rows, totals):
    """How many tracks the release has by the tags: the largest total of each disc, added up. 0 when unknown."""
    by_disc = {}
    for row in rows:
        for (album_id, disc), total in totals.items():
            if album_id == row["id"]:
                by_disc[disc] = max(by_disc.get(disc, 0), total)
    return sum(by_disc.values())


def _audio(row):
    low, high = row.get("low"), row.get("high")
    rate = f"{low} kbps" if low and low == high else f"{low} to {high} kbps" if low and high else ""
    return " · ".join(part for part in (row.get("format") or "", rate) if part)


def _keeper(rows):
    return sorted(rows, key=lambda row: (-int(row.get("tracks") or 0), str(row.get("path") or "")))[0]


def groups():
    """Every split album in the library, with the folder that would stay first."""
    found = {}
    for row in db.fetchall(_ROWS_SQL.format(where="")):
        found.setdefault(_key(row), []).append(dict(row))
    result, candidates = [], []
    for rows in found.values():
        if any(row.get("locked") for row in rows) or not is_split(rows):
            continue
        candidates.append(rows)
    totals = tag_totals([row["id"] for rows in candidates for row in rows])
    for rows in candidates:
        keep = _keeper(rows)
        ordered = [keep] + sorted((row for row in rows if row["id"] != keep["id"]), key=lambda row: str(row.get("path") or ""))
        have = sum(int(row.get("tracks") or 0) for row in rows)
        expected = max(int(row.get("expected") or 0) for row in rows) or expected_from_tags(rows, totals)
        result.append({
            "artist": keep.get("artist") or "", "title": keep.get("title") or "", "year": keep.get("release_year"),
            "keep_id": keep["id"], "tracks": have,
            # How many tracks the release has, when the library knows (a matched release, or the tags' track total).
            "expected": expected or None, "matched": bool(keep.get("release")), "release": keep.get("release") or "",
            # The mark of a rename that went wrong: the folder names are the same once the numbers are taken out
            # ("Album [128]" and "Album [192]"). Anything else may be two downloads matched to one release.
            "alike": names_alike([row.get("path") for row in rows]),
            "missing": missing_positions(rows, expected),
            "folders": [{"id": row["id"], "path": row.get("path") or "", "name": os.path.basename(os.path.normpath(row.get("path") or "")),
                         "tracks": int(row.get("tracks") or 0), "audio": _audio(row), "where": where(row)} for row in ordered],
        })
    result.sort(key=lambda group: (group["artist"].casefold(), group["title"].casefold()))
    return result


def _checked(album_ids, keep_id=None):
    ids = [str(item) for item in album_ids or []]
    if len(set(ids)) < 2:
        raise AppError("Pick the folders of one album", 400)
    rows = [dict(row) for row in db.fetchall(_ROWS_SQL.format(where="WHERE al.id = ANY(%s::uuid[])"), (ids,))]
    if len(rows) != len(set(ids)):
        raise AppError("One of those albums is no longer in the library", 404)
    if len({_key(row) for row in rows}) != 1:
        raise AppError("Those folders are not the same album of one artist in one place, so they are not combined", 400)
    if any(row.get("locked") for row in rows):
        raise AppError("One of those albums is locked. Unlock it to combine the folders.", 409)
    if not is_split(rows):
        raise AppError("Those folders hold some of the same tracks, so they are copies, not parts of one album. "
                       "Use the Duplicate window for them.", 400)
    keep = next((row for row in rows if row["id"] == str(keep_id)), None) if keep_id else None
    keep = keep or _keeper(rows)
    return keep, [row for row in rows if row["id"] != keep["id"]]


def _files(folder):
    """Every file under folder, as paths relative to it."""
    found = []
    for base, dirs, names in os.walk(folder):
        dirs[:] = sorted(name for name in dirs if not name.startswith((".", "@")))
        for name in sorted(names):
            if not name.startswith("."):
                found.append(os.path.relpath(os.path.join(base, name), folder))
    return found


def _is_audio(name):
    from resonance.scanner import AUDIO_EXTS

    return os.path.splitext(name)[1].lower() in AUDIO_EXTS


def plan(album_ids, keep_id=None):
    """What combining would do, without changing anything."""
    keep, others = _checked(album_ids, keep_id)
    moves, left = [], []
    taken = set()
    nested = _nested_albums(others)
    for row in others:
        for rel in _files(row["path"]):
            source = os.path.join(row["path"], rel)
            if any(source.startswith(folder + os.sep) for folder in nested):
                continue                                  # a folder inside it is an album of its own
            target = os.path.join(keep["path"], rel)
            item = {"source": source, "target": target, "audio": _is_audio(rel), "album_id": row["id"]}
            if os.path.lexists(target) or os.path.normcase(target) in taken:
                left.append(item)
            else:
                taken.add(os.path.normcase(target))
                moves.append(item)
    return {"keep": keep, "others": others, "moves": moves, "left": left}


def _nested_albums(rows):
    """Album folders that sit inside one of these folders."""
    found = []
    for row in rows:
        base = os.path.normpath(row["path"])
        for item in db.fetchall("SELECT path FROM albums WHERE left(path, %s) = %s", (len(base) + 1, base + os.sep)):
            found.append(os.path.normpath(item["path"]))
    return found


def _leftovers(folder):
    """Files still in a folder after a combine (any name, hidden ones too)."""
    found = 0
    for _base, _dirs, names in os.walk(folder):
        found += len(names)
    return found


LEFTOVERS = "Left over from combining"


def _set_aside(folder, keep_path):
    """Move every file still in folder into keep_path/LEFTOVERS/<folder name>/, never overwriting. Returns the moves,
    in the shape of the combine's own, so undo puts them back too."""
    base = os.path.join(keep_path, LEFTOVERS, os.path.basename(os.path.normpath(folder)))
    moved = []
    for root, _dirs, names in os.walk(folder):
        for name in names:
            source = os.path.join(root, name)
            target = os.path.join(base, os.path.relpath(source, folder))
            stem, ext = os.path.splitext(target)
            number = 2
            while os.path.lexists(target):
                target = f"{stem} ({number}){ext}"
                number += 1
            _move(source, target)
            moved.append({"source": source, "target": target, "audio": False, "album_id": ""})
    return moved


def _add_to_record(record_id, moves, removed):
    """Add moves to a combine's undo record that was already written."""
    import json

    if not record_id:
        return
    try:
        body, path = _record(record_id)
        body["moves"] = (body.get("moves") or []) + [{"source": item["source"], "target": item["target"], "audio": False}
                                                    for item in moves]
        body["removed"] = list(removed)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(body, handle, ensure_ascii=False, indent=1)
    except (AppError, OSError, ValueError):
        logger.exception("could not add the set-aside files to the undo record")


def _guard(path):
    from resonance.paths import allowed, mount_writable

    if not path or not os.path.isdir(path):
        raise AppError(f"{path} is not on disk now (moved, deleted, or its drive is not mounted). Scan the artist to "
                       "bring the library in line with the folders, then look again.")
    if not allowed(path) or not mount_writable(path):
        raise AppError(f"{path} is outside a writable music folder", 403)


def _move(source, target):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.lexists(target):
        raise AppError(f"{target} already exists")
    try:
        os.rename(source, target)
    except OSError:
        shutil.move(source, target)


def combine(album_ids, keep_id=None):
    """Move the tracks of a split album into one folder. Returns what was done."""
    from resonance.library import _scan_is_running, folder_has_audio

    if _scan_is_running():
        raise AppError("Wait for the running scan to finish", 409)
    todo = plan(album_ids, keep_id)
    keep, others = todo["keep"], todo["others"]
    for row in [keep, *others]:
        _guard(row["path"])
    moved = []
    failed = None
    try:
        for item in todo["moves"]:
            _move(item["source"], item["target"])
            moved.append(item)
    except (AppError, OSError) as exc:
        failed = exc
    finally:
        # The library follows every file that did move, also when a later one failed.
        audio = [item for item in moved if item["audio"]]
        if audio:
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE tracks t SET file_path = m.new, album_id = %s FROM unnest(%s::text[], %s::text[]) AS m(old, new) "
                    "WHERE t.file_path = m.old",
                    (keep["id"], [item["source"] for item in audio], [item["target"] for item in audio]))
    # Written before anything else can go wrong, so a combine that stopped half way can still be taken back.
    record = remember(keep, others, moved, [])
    if failed is not None:
        raise AppError(f"Stopped after {len(moved)} files: {failed}. What moved can be undone from Combined earlier.")
    removed, kept_folders, kept_aside = [], [], []
    for row in others:
        if db.fetchone("SELECT 1 AS hit FROM tracks WHERE album_id = %s LIMIT 1", (row["id"],)) or folder_has_audio(row["path"]):
            kept_folders.append(row["path"])        # a file with the same name was already in the folder that stays
            continue
        db.execute("DELETE FROM albums WHERE id = %s", (row["id"],))
        if _leftovers(row["path"]):
            # Artwork, an .nfo, a .cue or a log that has a namesake in the folder that stays. It is not thrown away:
            # it goes into a folder for it inside the folder that stays, where it can be looked through and kept.
            try:
                kept_aside += _set_aside(row["path"], keep["path"])
            except (AppError, OSError) as exc:
                logger.info("could not set aside what was left in %s: %s", row["path"], exc)
                kept_folders.append(row["path"])
                continue
        if _leftovers(row["path"]):
            kept_folders.append(row["path"])
            continue
        try:
            shutil.rmtree(row["path"])               # empty folders only: every file in it was moved
            removed.append(row["path"])
        except OSError as exc:
            logger.info("could not remove %s: %s", row["path"], exc)
            kept_folders.append(row["path"])
    if kept_aside:
        _add_to_record(record, kept_aside, removed)
    try:
        from resonance import completeness, history

        completeness.recompute_album(keep["id"])
        history.record("combined", f"{keep.get('artist') or ''} — {keep.get('title') or ''}", "album", keep["path"],
                       f"{len([item for item in moved if item['audio']])} tracks from {len(others)} other folders moved into this one")
    except Exception:
        logger.info("after combining a split album", exc_info=True)
    return {"keep_id": keep["id"], "path": keep["path"], "tracks": len([item for item in moved if item["audio"]]),
            "files": len(moved), "left": len(todo["left"]), "removed": removed, "kept_folders": kept_folders,
            "set_aside": len(kept_aside), "aside_folder": os.path.join(keep["path"], LEFTOVERS) if kept_aside else "",
            "undo": record}


# ---- Undo -----------------------------------------------------------------------------------------------------------
# Every combine writes down which file went where, so it can be taken back: the files return to the folders they
# came from, and a scan of those folders lists them as albums again.

UNDO_KEPT = 200


def _undo_dir():
    from resonance.paths import config_dir

    path = os.path.join(config_dir(), "split-albums")
    os.makedirs(path, exist_ok=True)
    return path


def remember(keep, others, moved, removed):
    """Write the record of one combine. Returns its id, or "" when it could not be written."""
    import json
    import time
    import uuid

    if not moved:
        return ""
    record_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    body = {
        "id": record_id, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "artist": keep.get("artist") or "", "title": keep.get("title") or "", "kept": keep["path"],
        "from": [row["path"] for row in others], "removed": list(removed),
        "moves": [{"source": item["source"], "target": item["target"], "audio": bool(item["audio"])} for item in moved],
    }
    try:
        folder = _undo_dir()
        with open(os.path.join(folder, record_id + ".json"), "w", encoding="utf-8") as handle:
            json.dump(body, handle, ensure_ascii=False, indent=1)
        for name in sorted(os.listdir(folder), reverse=True)[UNDO_KEPT:]:
            os.remove(os.path.join(folder, name))
    except OSError:
        logger.exception("could not write the undo record of a combine")
        return ""
    return record_id


def _record(record_id):
    import json
    import re

    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}", str(record_id or "")):
        raise AppError("Unknown combine", 404)
    path = os.path.join(_undo_dir(), record_id + ".json")
    if not os.path.isfile(path):
        raise AppError("That combine is no longer on record", 404)
    with open(path, encoding="utf-8") as handle:
        return json.load(handle), path


def undoable():
    """The combines that can be taken back, newest first."""
    import json

    found = []
    try:
        names = sorted(os.listdir(_undo_dir()), reverse=True)
    except OSError:
        return found
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(_undo_dir(), name), encoding="utf-8") as handle:
                body = json.load(handle)
        except (OSError, ValueError):
            continue
        moves = body.get("moves") or []
        found.append({"id": body.get("id") or name[:-5], "at": body.get("at") or "", "artist": body.get("artist") or "",
                      "title": body.get("title") or "", "kept": body.get("kept") or "", "from": body.get("from") or [],
                      "tracks": sum(1 for item in moves if item.get("audio")), "files": len(moves)})
    return found


def undo(record_id):
    """Take one combine back: every file that was moved returns to the folder it came from.

    A file that is no longer where the combine put it is left out, and a place that is taken again is not
    overwritten. The library is not edited here: the caller scans the folders, which lists the albums again."""
    from resonance.library import _scan_is_running

    if _scan_is_running():
        raise AppError("Wait for the running scan to finish", 409)
    body, path = _record(record_id)
    back, skipped = 0, 0
    for item in body.get("moves") or []:
        source, target = item.get("source") or "", item.get("target") or ""
        if not source or not target or not os.path.isfile(target) or os.path.lexists(source):
            skipped += 1
            continue
        _guard(os.path.dirname(target))
        _move(target, source)
        back += 1
    if back or not skipped:
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        from resonance import history

        history.record("uncombined", f"{body.get('artist') or ''} — {body.get('title') or ''}", "album", body.get("kept") or "",
                       f"{back} files moved back to {len(body.get('from') or [])} folders")
    except Exception:
        logger.info("history after undoing a combine", exc_info=True)
    return {"back": back, "skipped": skipped, "folders": [body.get("kept") or "", *(body.get("from") or [])]}
