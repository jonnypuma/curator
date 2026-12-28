"""Merge one show folder into another folder of the same show.

Every file of the folder that goes away moves into the folder that stays, season folder by season folder. A file
whose name is already there is never overwritten: it stays where it is. The old folder is deleted (into the recycle
bin when it is on) only when no video is left in it. The episode rows of the moved files are pointed at the show
that stays, so what the library knows about them (status, watched, metadata, locks) is kept.
"""
from __future__ import annotations

import logging
import os
import re
import shutil

from curator.video import delete, naming
from resonance import db
from resonance.errors import AppError
from resonance.paths import inside

logger = logging.getLogger(__name__)

KEEP_FOLDER = "|keep-folder"      # leave the emptied folder on disk
BEST = "|best"                    # where both folders hold a file of the same name, keep the better one
_SEASON = re.compile(r"^(?:season|series|staffel|saison|s)[ ._-]*(\d{1,4})$", re.I)
_PART = ".curator-merge-part"


def season_of(name):
    """The season a folder name stands for (Season 1, Season 01, S01, Specials), or None."""
    text = str(name or "").strip()
    if text.lower() in {"specials", "special"}:
        return 0
    match = _SEASON.match(text)
    return int(match.group(1)) if match else None


def _skipped(name):
    return name.startswith(".") or name.startswith("@")


def _show(show_id):
    row = db.fetchone("SELECT id::text AS id, title, year, path, root FROM tv_shows WHERE id = %s", (show_id,))
    if not row:
        raise AppError("Show not found", 404)
    return row


def _same_folder(left, right):
    first, second = os.path.realpath(left), os.path.realpath(right)
    return delete._norm(first) == delete._norm(second) or inside(first, second) or inside(second, first)


def _checked(keep_id, drop_id):
    if str(keep_id) == str(drop_id):
        raise AppError("Choose two different show folders", 400)
    keep, drop = _show(keep_id), _show(drop_id)
    for row in (keep, drop):
        if str(row.get("path") or "").startswith("wanted://"):
            raise AppError(f"{row.get('title') or 'This show'} is still waiting for its files")
        if not os.path.isdir(row.get("path") or ""):
            raise AppError(f"{row.get('path')} is not a folder that can be read now")
    if _same_folder(keep["path"], drop["path"]):
        raise AppError("Both shows use the same folder, so there is nothing to merge")
    delete._guard(keep["path"], keep.get("root"), "tv")
    delete._guard(drop["path"], drop.get("root"), "tv")
    return keep, drop


def _season_folders(folder):
    """Season number -> the name of that season's folder, for the folder that stays."""
    found = {}
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return found
    for name in names:
        number = season_of(name)
        if number is not None and number not in found and os.path.isdir(os.path.join(folder, name)):
            found[number] = name
    return found


def plan_folders(keep_path, drop_path):
    """Which files move where, and which stay because that name is already in the folder that stays."""
    seasons = _season_folders(keep_path)
    moves, conflicts, taken = [], [], set()
    for folder, dirs, files in os.walk(drop_path):
        dirs[:] = sorted(name for name in dirs if not _skipped(name))
        rel_dir = os.path.relpath(folder, drop_path)
        parts = [] if rel_dir == "." else rel_dir.split(os.sep)
        if parts:
            number = season_of(parts[0])
            if number is not None and number in seasons:
                parts[0] = seasons[number]
        for name in sorted(files):
            if _skipped(name) or name.endswith(_PART):
                continue
            source = os.path.join(folder, name)
            target = os.path.join(keep_path, *parts, name)
            try:
                size = os.path.getsize(source)
            except OSError:
                size = 0
            item = {"source": source, "target": target, "size": size, "video": naming.is_video(name),
                    "name": os.path.join(*parts, name)}
            key = delete._norm(target)
            if os.path.lexists(target) or key in taken:
                conflicts.append(item)
                continue
            taken.add(key)
            moves.append(item)
    return moves, conflicts


def _same_disk(left, right):
    try:
        return os.stat(left).st_dev == os.stat(right).st_dev
    except OSError:
        return False


def _gb(size):
    return f"{size / 1024 ** 3:.2f} GB" if size >= 1024 ** 3 else f"{size / 1024 ** 2:.0f} MB"


def _count(number, noun):
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _file_rows(paths):
    rows = db.fetchall(
        "SELECT path, height, resolution, source_format, video_source, hdr_format, bitrate_mbps, size_bytes "
        "FROM video_files WHERE path = ANY(%s)", (list(paths),)) if paths else []
    return {row["path"]: dict(row) for row in rows}


def _copy_label(row, size):
    parts = [str(row.get("resolution") or "").strip(), str(row.get("source_format") or row.get("video_source") or "").strip(),
             _gb(int(row.get("size_bytes") or size or 0))]
    return ", ".join(part for part in parts if part)


def rate_clashes(conflicts):
    """Say for each video that is in both folders which copy is the better one (copies.score). A tie keeps the one
    already in the folder that stays."""
    from curator.video import copies

    videos = [item for item in conflicts if item["video"]]
    known = _file_rows([item["source"] for item in videos] + [item["target"] for item in videos])
    for item in videos:
        try:
            there = os.path.getsize(item["target"])
        except OSError:
            there = 0
        incoming = known.get(item["source"]) or {"size_bytes": item["size"]}
        existing = known.get(item["target"]) or {"size_bytes": there}
        item["winner"] = "incoming" if copies.score(incoming) > copies.score(existing) else "existing"
        item["incoming"] = _copy_label(incoming, item["size"])
        item["existing"] = _copy_label(existing, there)
    return videos


def plan(keep_id, drop_id):
    """What a merge would do, without changing anything."""
    keep, drop = _checked(keep_id, drop_id)
    moves, conflicts = plan_folders(keep["path"], drop["path"])
    videos = [item for item in moves if item["video"]]
    held = rate_clashes(conflicts)
    size = sum(item["size"] for item in moves)
    same_disk = _same_disk(keep["path"], drop["path"])
    lines = []
    if moves:
        lines.append(f"{_count(len(moves), 'file')} ({_count(len(videos), 'video')}, {_gb(size)}) will move from "
                     f"{drop['path']} into {keep['path']}.")
        if not same_disk:
            lines.append("The two folders are on different disks, so the files are copied, checked and then removed from "
                         "the old folder. That takes a while for a big show.")
    else:
        lines.append(f"No file will move: {drop['path']} holds nothing that {keep['path']} does not already have.")
    if held:
        lines.append(f"{_count(len(held), 'video')} already in the folder that stays under the same name. Nothing is "
                     f"overwritten: choose below what happens to them.")
    other = len(conflicts) - len(held)
    if other:
        lines.append(f"{_count(other, 'other file')} (artwork, .nfo) already in the folder that stays are not overwritten.")
    return {
        "keep": {"id": keep["id"], "title": keep.get("title") or "", "path": keep["path"], "root": keep.get("root")},
        "drop": {"id": drop["id"], "title": drop.get("title") or "", "path": drop["path"], "root": drop.get("root")},
        "moves": moves, "conflicts": conflicts, "videos": len(videos), "videos_left": len(held),
        "clashes": [{"name": item["name"], "existing": item["existing"], "incoming": item["incoming"],
                     "winner": item["winner"]} for item in held],
        "size_bytes": size, "same_disk": same_disk, "lines": lines,
    }


def summary(todo):
    """The part of a plan the page needs."""
    return {"keep": {key: todo["keep"][key] for key in ("id", "title", "path")},
            "drop": {key: todo["drop"][key] for key in ("id", "title", "path")},
            "lines": todo["lines"], "files": len(todo["moves"]), "videos": todo["videos"],
            "videos_left": todo["videos_left"], "clashes": todo["clashes"], "size_bytes": todo["size_bytes"],
            "same_disk": todo["same_disk"]}


def _move_file(source, target):
    """Move one file. Across disks: copy beside the target, check the size, then swap in and remove the original."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.lexists(target):
        raise AppError(f"{target} already exists")
    try:
        os.rename(source, target)
        return
    except OSError:
        pass
    part = target + _PART
    try:
        shutil.copy2(source, part)
        if os.path.getsize(part) != os.path.getsize(source):
            raise AppError(f"The copy of {os.path.basename(source)} does not match the original, so the original was left in place")
        os.rename(part, target)
    except OSError as exc:
        _forget(part)
        raise AppError(f"Could not copy {os.path.basename(source)}: {exc.strerror or exc}") from exc
    except AppError:
        _forget(part)
        raise
    try:
        os.remove(source)
    except OSError as exc:
        # The copy is in place and checked: count it as moved, and leave the original for the user.
        logger.warning("copied %s, but the original could not be removed: %s", source, exc)


def _forget(path):
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def videos_left(folder):
    """How many video files are still under folder, at any depth."""
    count = 0
    for _folder, _dirs, files in os.walk(folder):
        count += sum(1 for name in files if naming.is_video(name))
    return count


def _mapped(value, moved):
    """value with every moved path replaced, at any depth of a JSON value."""
    if isinstance(value, str):
        return moved.get(value, value)
    if isinstance(value, list):
        return [_mapped(item, moved) for item in value]
    if isinstance(value, dict):
        return {key: _mapped(item, moved) for key, item in value.items()}
    return value


def repoint(keep_id, drop_id, done):
    """Point the library at the moved files and hand their episode rows to the show that stays.

    done holds (old path, new path) of every moved file. An episode the kept show did not have (or had only as a
    missing placeholder) moves over as it is, with its status, watched state, metadata and locks. An episode the kept
    show already has a file for becomes a second copy of it. Returns how many episode rows moved over."""
    import json

    from curator.video.store_edits import _fold_episode

    moved = dict(done)
    if not moved:
        return 0
    olds, news = list(moved), list(moved.values())
    adopted = 0
    with db.transaction() as conn:
        # Nothing was at the new paths before the move, so a file row or a copy row that names one is stale.
        conn.execute("DELETE FROM video_files WHERE path = ANY(%s)", (news,))
        conn.execute("DELETE FROM episode_copies WHERE path = ANY(%s)", (news,))
        pairs = "unnest(%s::text[], %s::text[]) AS m(old, new)"
        conn.execute(f"UPDATE video_files f SET path = m.new FROM {pairs} WHERE f.path = m.old", (olds, news))
        conn.execute(f"UPDATE episode_copies c SET path = m.new FROM {pairs} WHERE c.path = m.old", (olds, news))
        conn.execute(f"UPDATE tv_episodes e SET path = m.new FROM {pairs} WHERE e.show_id = %s AND e.path = m.old",
                     (olds, news, drop_id))
        conn.execute(f"UPDATE tv_episodes e SET nfo_path = m.new FROM {pairs} WHERE e.show_id = %s AND e.nfo_path = m.old",
                     (olds, news, drop_id))
        rows = conn.execute(
            "SELECT e.id, e.season_number, e.episode_number, e.path, e.file_id, e.playcount, e.artwork, f.external_subtitles "
            "FROM tv_episodes e LEFT JOIN video_files f ON f.id = e.file_id "
            "WHERE e.show_id = %s AND NOT e.missing AND e.path = ANY(%s) ORDER BY e.season_number, e.episode_number",
            (drop_id, news),
        ).fetchall()
        for row in rows:
            art = _mapped(row["artwork"], moved)
            if art != row["artwork"]:
                conn.execute("UPDATE tv_episodes SET artwork = %s::jsonb WHERE id = %s", (json.dumps(art), row["id"]))
            subs = _mapped(row["external_subtitles"], moved)
            if row["file_id"] and subs != row["external_subtitles"]:
                conn.execute("UPDATE video_files SET external_subtitles = %s::jsonb WHERE id = %s", (json.dumps(subs), row["file_id"]))
            twin = conn.execute(
                "SELECT id, missing, path FROM tv_episodes WHERE show_id = %s AND season_number = %s AND episode_number = %s",
                (keep_id, row["season_number"], row["episode_number"]),
            ).fetchone()
            if twin and twin["missing"]:
                conn.execute("DELETE FROM tv_episodes WHERE id = %s", (twin["id"],))
                twin = None
            if not twin:
                season = conn.execute(
                    "INSERT INTO tv_seasons (show_id, season_number) VALUES (%s, %s) "
                    "ON CONFLICT (show_id, season_number) DO UPDATE SET updated_at = NOW() RETURNING id",
                    (keep_id, row["season_number"]),
                ).fetchone()
                conn.execute("UPDATE tv_episodes SET show_id = %s, season_id = %s, updated_at = NOW() WHERE id = %s",
                             (keep_id, season["id"], row["id"]))
                adopted += 1
                continue
            conn.execute("UPDATE tv_episodes SET playcount = GREATEST(COALESCE(playcount, 0), %s), updated_at = NOW() WHERE id = %s",
                         (int(row["playcount"] or 0), twin["id"]))
            if twin["path"] == row["path"]:
                # The better copy took the place of the kept show's file: that episode now has this file. Second copies
                # the old row had move with it first, or the delete would take them along.
                conn.execute("UPDATE tv_episodes SET file_id = %s WHERE id = %s", (row["file_id"], twin["id"]))
                conn.execute(
                    "INSERT INTO episode_copies (episode_id, path, file_id) SELECT %s, path, file_id FROM episode_copies "
                    "WHERE episode_id = %s ON CONFLICT (episode_id, path) DO NOTHING", (twin["id"], row["id"]))
                conn.execute("DELETE FROM tv_episodes WHERE id = %s", (row["id"],))
            else:
                _fold_episode(conn, row["id"], twin["id"])
        # A second copy that moved while its episode's main file stayed behind (it lost a clash): the copy goes to the
        # same episode of the show that stays, so it is not taken along when the old show leaves the library.
        conn.execute(
            """
            UPDATE episode_copies c SET episode_id = k.id
            FROM tv_episodes o, tv_episodes k
            WHERE c.episode_id = o.id AND o.show_id = %s AND c.path = ANY(%s)
              AND k.show_id = %s AND k.season_number = o.season_number AND k.episode_number = o.episode_number
              AND NOT EXISTS (SELECT 1 FROM episode_copies x WHERE x.episode_id = k.id AND x.path = c.path)
            """,
            (drop_id, news, keep_id))
    return adopted


def _replace_with(source, target):
    """Put source in the place of target. The better copy is first brought next to the target and checked, and only
    then does the copy that was there go (to the recycle bin when it is on): a failure leaves the target as it was."""
    from resonance import trash

    part = target + _PART
    if os.path.lexists(part):
        raise AppError(f"{part} is in the way")
    _move_file(source, part)
    try:
        trash.discard(target, kind="episode", reason="Show merge: replaced by the better copy from the other folder")
        os.rename(part, target)
    except Exception:
        if not os.path.lexists(target) and os.path.isfile(part):
            os.rename(part, target)            # the better copy takes the place anyway
        elif os.path.isfile(part) and not os.path.lexists(source):
            _move_file(part, source)           # put it back where it came from
        raise


def _settle_clashes(todo, title, log, cancel=None):
    """Keep the better copy of each video that is in both folders. Runs after every other file has moved.
    Returns the (source, target) pairs that moved."""
    from resonance import trash

    done = []
    for item in todo["conflicts"]:
        if cancel is not None and cancel.is_set():
            break
        # Only a real clash: a file on disk in the folder that stays. Two files of the old folder that would land on
        # one name are not settled here; the second simply stays where it is.
        if not item["video"] or not os.path.isfile(item["target"]):
            continue
        if item.get("winner") == "incoming":
            if not os.path.isfile(item["source"]) or not os.path.getsize(item["source"]):
                log(f"{title}: {item['name']} left as it is, the copy that should replace it cannot be read")
                continue
            try:
                _replace_with(item["source"], item["target"])
            except (AppError, OSError) as exc:
                log(f"{title}: {item['name']} was left as it is ({exc})")
                continue
            done.append((item["source"], item["target"]))
            log(f"{title}: {item['name']} replaced by the better copy ({item['incoming']} over {item['existing']})")
        else:
            if not os.path.getsize(item["target"]):
                log(f"{title}: {item['name']} left in the old folder, the copy that should stay cannot be read")
                continue
            trash.discard(item["source"], kind="episode", reason="Show merge: the folder that stays had the better copy")
            log(f"{title}: {item['name']} deleted from the old folder, the folder that stays has the better copy "
                f"({item['existing']} over {item['incoming']})")
    return done


def apply_one(drop_id, dest, log, cancel=None):
    """Merge the show drop_id into the show named by dest. Returns the folders the players should read again."""
    from curator.video import scanner, store

    parts = str(dest or "").split("|")
    keep_id, flags = parts[0], set(parts[1:])
    remove_folder = KEEP_FOLDER.strip("|") not in flags
    todo = plan(keep_id, drop_id)
    keep, drop = todo["keep"], todo["drop"]
    title = keep["title"] or "Show"
    best = BEST.strip("|") in flags
    needed = todo["size_bytes"] + (sum(item["size"] for item in todo["conflicts"] if item["video"] and item.get("winner") == "incoming")
                                   if best else 0)
    if not todo["same_disk"] and needed > shutil.disk_usage(keep["path"]).free * 0.95:
        raise AppError(f"Not enough free space in {keep['path']} for {_gb(needed)}")
    done = []
    stopped = False
    try:
        for item in todo["moves"]:
            if cancel is not None and cancel.is_set():
                stopped = True
                break
            _move_file(item["source"], item["target"])
            done.append((item["source"], item["target"]))
            if item["video"]:
                log(f"{title}: moved {item['name']}")
        if best and not stopped:
            done += _settle_clashes(todo, title, log, cancel)
            stopped = cancel is not None and cancel.is_set()
    finally:
        # Whatever did move is recorded, also when a later file failed.
        try:
            adopted = repoint(keep["id"], drop["id"], done)
        except Exception as exc:
            adopted = 0
            log(f"{title}: the library rows could not be moved over ({exc}); the folder is read again instead")
    log(f"{title}: {_count(len(done), 'file')} moved from {drop['path']} into {keep['path']}, "
        f"{_count(adopted, 'episode')} kept {'its' if adopted == 1 else 'their'} status and watched marks")
    left = videos_left(drop["path"])
    if stopped and not left:
        log(f"{title}: the merge was stopped, so {drop['path']} and what is still in it stay where they are. "
            "Run the merge again to finish it.")
    elif left:
        why = "the merge was stopped" if stopped else "the folder that stays already has files with those names"
        log(f"{title}: {_count(left, 'video')} still in {drop['path']} because {why}. That folder stays in the library.")
    else:
        store.remove("show", [drop["id"]])
        if not remove_folder:
            log(f"{title}: {drop['path']} was left on disk. A later scan adds it back as an empty show.")
        else:
            from resonance import trash

            try:
                delete._guard(drop["path"], drop["root"], "tv")
                trash.discard(drop["path"], kind="show", reason="Show folder left without videos after it was merged into another folder")
                log(f"{title}: {drop['path']} removed, no video was left in it")
            except (AppError, OSError) as exc:
                log(f"{title}: {drop['path']} could not be removed ({exc})")
    scanner.run_targeted("tv", keep["root"], [keep["path"]], held=True)
    if left:
        scanner.run_targeted("tv", drop["root"], [drop["path"]], held=True)
    return [keep["path"], drop["path"]] if done else []


def sets():
    """The ids of every show that sits in several folders, one set for each. No folder is read."""
    from curator.video import copies

    twins = copies.show_twins()
    seen, found = set(), []
    for show_id, others in twins.items():
        if show_id in seen:
            continue
        members = {show_id, *others}
        seen |= members
        found.append(members)
    return found


def groups():
    """Every show that sits in several folders: the folder with the most episodes stays, the others merge into it."""
    twins = sets()
    if not twins:
        return []
    rows = db.fetchall(
        """
        SELECT s.id::text AS id, s.title, s.year, s.path,
               (SELECT count(*)::int FROM tv_episodes e WHERE e.show_id = s.id AND NOT e.missing) AS episodes,
               (SELECT COALESCE(SUM(f.size_bytes), 0)::bigint FROM tv_episodes e JOIN video_files f ON f.id = e.file_id
                 WHERE e.show_id = s.id) AS size_bytes
        FROM tv_shows s WHERE s.id = ANY(%s::uuid[])
        """,
        ([item for members in twins for item in members],),
    )
    by_id = {row["id"]: dict(row) for row in rows}
    found, placed = [], set()
    for members in twins:
        shows = sorted((by_id[item] for item in members if item in by_id),
                       key=lambda row: (-int(row["episodes"] or 0), -int(row["size_bytes"] or 0), row["path"] or ""))
        shows = [row for row in shows if row["id"] not in placed]
        if len(shows) < 2:
            continue
        placed.update(row["id"] for row in shows)
        keep, drops = shows[0], []
        for row in shows[1:]:
            entry = {"id": row["id"], "path": row["path"], "episodes": row["episodes"]}
            try:
                entry.update(summary(plan(keep["id"], row["id"])))
            except AppError as exc:
                entry["error"] = str(exc)
            drops.append(entry)
        year = f" ({keep['year']})" if keep.get("year") else ""
        found.append({"title": (keep.get("title") or "") + year,
                      "keep": {"id": keep["id"], "path": keep["path"], "episodes": keep["episodes"]}, "drops": drops})
    return sorted(found, key=lambda group: group["title"].lower())
