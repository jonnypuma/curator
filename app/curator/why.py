"""Why a library row looks the way it does: its status, its Duplicate pill, files left out of it, and what was sent
to the players for it. Everything here is read from what Curator already records; nothing is changed."""
from __future__ import annotations

import os

from resonance import db
from resonance.errors import AppError

LINES = 8


def _when(value):
    return str(value or "")[:16].replace("T", " ")


def _row(kind, item_id):
    if kind == "movie":
        row = db.fetchone(
            "SELECT title, year, status::text AS status, created_at, COALESCE(folder, path) AS folder, path, "
            "duplicate_release, wanted FROM movies WHERE id = %s", (item_id,))
    elif kind == "show":
        row = db.fetchone(
            "SELECT title, year, status::text AS status, created_at, path AS folder, path, wanted, "
            "(SELECT count(*)::int FROM tv_episodes e WHERE e.show_id = s.id AND e.status = 'NEW' AND NOT e.missing) AS new_inside, "
            "EXISTS (SELECT 1 FROM tv_episodes e WHERE e.show_id = s.id AND e.duplicate_release) AS duplicate_release "
            "FROM tv_shows s WHERE id = %s", (item_id,))
    elif kind == "season":
        row = db.fetchone(
            "SELECT s.title || ' season ' || x.season_number AS title, NULL::int AS year, x.status::text AS status, x.created_at, "
            "s.path AS folder, x.path, "
            "(SELECT count(*)::int FROM tv_episodes e WHERE e.season_id = x.id AND e.status = 'NEW' AND NOT e.missing) AS new_inside, "
            "EXISTS (SELECT 1 FROM tv_episodes e WHERE e.season_id = x.id AND e.duplicate_release) AS duplicate_release "
            "FROM tv_seasons x JOIN tv_shows s ON s.id = x.show_id WHERE x.id = %s", (item_id,))
    elif kind == "episode":
        row = db.fetchone(
            "SELECT s.title || ' S' || lpad(e.season_number::text, 2, '0') || 'E' || lpad(e.episode_number::text, 2, '0') AS title, "
            "NULL::int AS year, e.status::text AS status, e.created_at, s.path AS folder, e.path, e.missing, e.duplicate_release, "
            "(SELECT count(*)::int FROM episode_copies c WHERE c.episode_id = e.id) AS extra_files "
            "FROM tv_episodes e JOIN tv_shows s ON s.id = e.show_id WHERE e.id = %s", (item_id,))
    else:
        raise AppError("Why works on a movie, a show, a season or an episode", 400)
    if not row:
        raise AppError("That item is no longer in the library", 404)
    return dict(row)


def status_lines(kind, row):
    """Why the status column says what it says."""
    status = str(row.get("status") or "NEW").upper()
    added = _when(row.get("created_at"))
    lines = []
    if row.get("wanted"):
        lines.append("It is on the wanted list: there is no file for it yet.")
    if kind == "episode" and row.get("missing"):
        return ["Missing: the show's episode list has this episode and no file for it was found in the show folder."]
    if status == "NEW":
        lines.append(f"NEW: it was added on {added} and nobody has marked it Processed or Ignored since."
                     if added else "NEW: nobody has marked it Processed or Ignored yet.")
    else:
        lines.append(f"{status.title()}: it was marked that way. It was added on {added}." if added else f"{status.title()}.")
    inside = int(row.get("new_inside") or 0)
    if inside:
        lines.append(f"New episodes: {inside} episode{'' if inside == 1 else 's'} inside {'is' if inside == 1 else 'are'} still NEW."
                     " Marking this row Processed covers them.")
    return lines


def duplicate_lines(kind, item_id, row):
    lines = []
    if kind == "show":
        from curator.video import copies

        others = copies.show_twins([item_id]).get(str(item_id)) or []
        if others:
            paths = db.fetchall("SELECT path FROM tv_shows WHERE id = ANY(%s::uuid[]) ORDER BY path", (others,))
            lines.append("Duplicate: the same show sits in another folder (the same TheTVDB, TMDB or IMDb id and the same name, or the same title and year when it has no id): "
                         + ", ".join(item["path"] for item in paths) + ". The pill opens a window that can merge them.")
    if row.get("duplicate_release"):
        if kind in {"show", "season"}:
            lines.append("Duplicate: at least one episode inside has a second file of the same release.")
        else:
            lines.append("Duplicate: another file is the same release (the same source and resolution and about the same size)."
                         " The pill opens the comparison.")
    if kind == "episode" and int(row.get("extra_files") or 0):
        count = int(row["extra_files"])
        lines.append(f"This episode has {count} more file{'' if count == 1 else 's'} in the show folder.")
    return lines


def _prefix(folder):
    from resonance.paths import like_prefix

    return folder, like_prefix(folder)


def left_out_lines(folder):
    if not folder:
        return []
    rows = db.fetchall(
        "SELECT path, seconds, allowed FROM left_out_files WHERE path LIKE %s ORDER BY path LIMIT %s", (_prefix(folder)[1], LINES))
    return [f"{os.path.basename(item['path'])} ({int(item['seconds'] or 0)} s) was "
            + ("added anyway on request." if item["allowed"] else "left out because it is shorter than the minimum length. Tools, Left out files can add it.")
            for item in rows]


def player_lines(folder, path):
    if not folder:
        return []
    exact, like = _prefix(folder)
    rows = db.fetchall(
        "SELECT received_at, source, outcome, message FROM work_events WHERE lane = 'library' "
        "AND (path = %s OR path LIKE %s OR path = %s) ORDER BY received_at DESC LIMIT %s", (exact, like, path or exact, LINES))
    return [f"{_when(item['received_at'])} {str(item['source'] or '').title()}"
            f"{' (failed)' if item['outcome'] == 'error' else ''}: {item['message']}" for item in rows]


def history_lines(folder, path):
    if not folder:
        return []
    exact, like = _prefix(folder)
    rows = db.fetchall(
        "SELECT at, action, detail, reason FROM activity_history WHERE path = %s OR path LIKE %s OR path = %s "
        "ORDER BY at DESC LIMIT %s", (exact, like, path or exact, LINES))
    return [f"{_when(item['at'])} {item['action']}: {item['detail']}" + (f" (asked by: {item['reason']})" if item["reason"] else "")
            for item in rows]


def explain(kind, item_id):
    row = _row(kind, item_id)
    folder, path = row.get("folder") or "", row.get("path") or ""
    if str(folder).startswith(("wanted://", "missing://")):
        folder = ""
    year = f" ({row['year']})" if row.get("year") else ""
    title = (row.get("title") or "") + year
    sections = [
        ("Status", status_lines(kind, row), ""),
        ("Duplicate", duplicate_lines(kind, item_id, row), "It is not flagged as a duplicate."),
        ("Files left out", left_out_lines(folder), "No file in its folder was left out."),
        ("Sent to the players", player_lines(folder, path), "Nothing in the log was sent to a player for its folder."),
        ("History", history_lines(folder, path), "Nothing in the activity history for its folder."),
    ]
    return {"title": title, "path": path if not str(path).startswith("missing://") else "",
            "sections": [{"heading": heading, "lines": lines, "empty": empty} for heading, lines, empty in sections]}
