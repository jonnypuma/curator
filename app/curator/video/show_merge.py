"""Merge one show folder into another folder of the same show.

Every file of the folder that goes away moves into the folder that stays, season folder by season folder. A file
whose name is already there is never overwritten: it stays where it is. The old folder is deleted (into the recycle
bin when it is on) only when no video is left in it. The library then reads the kept folder again.
"""
from __future__ import annotations

import os
import re
import shutil

from curator.video import delete, naming
from resonance import db
from resonance.errors import AppError
from resonance.paths import inside

KEEP_FOLDER = "|keep-folder"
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


def plan(keep_id, drop_id):
    """What a merge would do, without changing anything."""
    keep, drop = _checked(keep_id, drop_id)
    moves, conflicts = plan_folders(keep["path"], drop["path"])
    videos = [item for item in moves if item["video"]]
    held = [item for item in conflicts if item["video"]]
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
        names = ", ".join(item["name"] for item in held[:6]) + (f", and {len(held) - 6} more" if len(held) > 6 else "")
        lines.append(f"{_count(len(held), 'video')} already in the folder that stays under the same name, left in the old "
                     f"folder so that nothing is overwritten: {names}.")
    other = len(conflicts) - len(held)
    if other:
        lines.append(f"{_count(other, 'other file')} (artwork, .nfo) already in the folder that stays are not overwritten.")
    if held:
        lines.append("The old folder still holds videos after the merge, so it stays and stays in the library.")
    return {
        "keep": {"id": keep["id"], "title": keep.get("title") or "", "path": keep["path"]},
        "drop": {"id": drop["id"], "title": drop.get("title") or "", "path": drop["path"]},
        "moves": moves, "conflicts": conflicts, "videos": len(videos), "videos_left": len(held),
        "size_bytes": size, "same_disk": same_disk, "lines": lines,
    }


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
    os.remove(source)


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


def apply_one(drop_id, dest, log, cancel=None):
    """Merge the show drop_id into the show named by dest. Returns the folders the players should read again."""
    from curator.video import scanner, store

    remove_folder = not str(dest or "").endswith(KEEP_FOLDER)
    keep_id = str(dest or "").replace(KEEP_FOLDER, "")
    todo = plan(keep_id, drop_id)
    keep, drop = todo["keep"], todo["drop"]
    title = keep["title"] or "Show"
    if not todo["same_disk"] and todo["size_bytes"] > shutil.disk_usage(keep["path"]).free * 0.95:
        raise AppError(f"Not enough free space in {keep['path']} for {_gb(todo['size_bytes'])}")
    moved = 0
    stopped = False
    for item in todo["moves"]:
        if cancel is not None and cancel.is_set():
            stopped = True
            break
        _move_file(item["source"], item["target"])
        moved += 1
        if item["video"]:
            log(f"{title}: moved {item['name']}")
    log(f"{title}: {_count(moved, 'file')} moved from {drop['path']} into {keep['path']}")
    left = videos_left(drop["path"])
    drop_root = (db.fetchone("SELECT root FROM tv_shows WHERE id = %s", (drop["id"],)) or {}).get("root")
    keep_root = (db.fetchone("SELECT root FROM tv_shows WHERE id = %s", (keep["id"],)) or {}).get("root")
    if left:
        why = "the merge was stopped" if stopped else "the folder that stays already has files with those names"
        log(f"{title}: {_count(left, 'video')} still in {drop['path']} because {why}. That folder stays in the library.")
    else:
        store.remove("show", [drop["id"]])
        if not remove_folder:
            log(f"{title}: {drop['path']} was left on disk. A later scan adds it back as an empty show.")
        else:
            from resonance import trash

            try:
                delete._guard(drop["path"], drop_root, "tv")
                trash.discard(drop["path"], kind="show", reason="Show folder left without videos after it was merged into another folder")
                log(f"{title}: {drop['path']} removed, no video was left in it")
            except (AppError, OSError) as exc:
                log(f"{title}: {drop['path']} could not be removed ({exc})")
    scanner.run_targeted("tv", keep_root, [keep["path"]], held=True)
    if left:
        scanner.run_targeted("tv", drop_root, [drop["path"]], held=True)
    return [keep["path"], drop["path"]] if moved else []
