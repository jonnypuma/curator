"""After a duplicate delete, hand the copy that is kept to Radarr or Sonarr.

Radarr and Sonarr only look in their own folder for an item. When the copy deleted was the one in that folder and the
copy kept is in another (often another drive), a rescan finds nothing, the movie or episode counts as missing, and the
app downloads it again. So:

- Radarr: a movie is one folder. When no copy is left in Radarr's folder, Radarr is pointed at the folder of the copy
  that is kept (the movie's path, without moving files) and rescans, so it links the kept file.
- Sonarr: a series is one folder holding every episode. When none of the show's folders in the library is Sonarr's,
  Sonarr is pointed at the one that is left. When Sonarr's folder is still in use and the kept episode sits in another
  folder of the same show, moving Sonarr would lose the other episodes, so the answer says what to do instead.

Each function returns a line for the person who deleted (empty when there is nothing to say) and never raises.
"""
from __future__ import annotations

import logging
import os

from resonance import db

logger = logging.getLogger(__name__)


def _rows():
    from curator import automation

    auto, _notify = automation.current()
    return auto.get("path_mappings") or []


def _clean(path):
    from curator import automation

    return automation.clean_path(path)


def _local(path, source):
    from curator import automation

    return automation.map_path(path, _rows(), source)


def _remote(path, source):
    """A library path as the app sees it. None when the app's paths are mapped and nothing maps this one."""
    from curator import path_map

    chosen = [row for row in _rows() if (row or {}).get("source", "any") in ("any", source)]
    chosen.sort(key=lambda row: row.get("source") != "any", reverse=True)
    mapped = path_map.translate(path, [(row.get("local"), row.get("remote")) for row in chosen])
    return mapped if mapped is not None else (_clean(path) if not chosen else None)


def _same(left, right):
    a, b = _clean(left), _clean(right)
    return bool(a) and os.path.normcase(a) == os.path.normcase(b)


def movie(tmdb_id):
    """Rescan the movie in Radarr, pointing Radarr at the kept copy's folder first when its own folder lost the movie."""
    from curator import radarr

    url, key, _cfg = radarr._settings()
    if not url or not key or not str(tmdb_id or "").strip():
        return ""
    try:
        record = radarr._existing(url, key, tmdb_id)
        if not record or not record.get("id"):
            return ""
        folders = [row["path"] for row in db.fetchall(
            "SELECT path FROM movies WHERE btrim(tmdb_id) = %s AND COALESCE(path, '') <> '' ORDER BY created_at, id",
            (str(tmdb_id).strip(),))]
        if not folders:
            return ""
        theirs = _local(record.get("path"), "radarr")
        if any(_same(theirs, folder) for folder in folders):
            radarr.rescan_movie(movie_id=record["id"])
            return ""
        kept = folders[0]
        target = _remote(kept, "radarr")
        title = record.get("title") or "the movie"
        if not target:
            radarr.rescan_movie(movie_id=record["id"])
            return (f"Radarr still looks for {title} in {record.get('path')}. No path mapping turns {kept} into a "
                    "Radarr path, so point Radarr at that folder yourself, or it may download the movie again.")
        record["path"] = target
        radarr._api("PUT", f"/movie/{int(record['id'])}", url, key, payload=record, params={"moveFiles": "false"})
        radarr.rescan_movie(movie_id=record["id"])
        logger.info("Radarr movie %s now points at %s, the kept copy", record["id"], target)
        return f"Radarr now uses the copy you kept: {title} points at {kept}."
    except Exception as exc:
        logger.warning("could not hand the kept copy of tmdb %s to Radarr: %s", tmdb_id, exc)
        try:
            radarr.rescan_movie(tmdb_id=tmdb_id)
        except Exception:
            pass
        return f"Radarr could not be pointed at the copy you kept ({exc}). Check it in Radarr, or it may download the movie again."


def series(tvdb_id, kept_paths=()):
    """Rescan the show in Sonarr. kept_paths are the files of the episodes whose other copy was deleted."""
    from curator import sonarr

    url, key = sonarr._settings()
    if not url or not key or not str(tvdb_id or "").strip():
        return ""
    try:
        record = sonarr.series_by_tvdb(tvdb_id, url, key)
        if not record or not record.get("id"):
            return ""
        folders = [row["path"] for row in db.fetchall(
            "SELECT s.path FROM tv_shows s WHERE btrim(s.tvdb_id) = %s AND COALESCE(s.path, '') <> '' "
            "AND EXISTS (SELECT 1 FROM tv_episodes e WHERE e.show_id = s.id AND COALESCE(e.path, '') <> '') "
            "ORDER BY s.created_at, s.id", (str(tvdb_id).strip(),))]
        theirs = _local(record.get("path"), "sonarr")
        title = record.get("title") or "the show"
        if not folders or any(_same(theirs, folder) for folder in folders):
            sonarr.rescan_series(series_id=record["id"])
            outside = [path for path in kept_paths or [] if path and not _inside(path, theirs)]
            if outside:
                name = os.path.basename(outside[0])
                more = f" and {len(outside) - 1} more" if len(outside) > 1 else ""
                return (f"Sonarr keeps {title} in {record.get('path')}, but the copy you kept ({name}{more}) is in another "
                        "folder, so Sonarr counts it as missing and may download it again. Tools, Merge show folders "
                        "moves it into one folder.")
            return ""
        if len(folders) > 1:
            sonarr.rescan_series(series_id=record["id"])
            return (f"Sonarr keeps {title} in {record.get('path')}, which no longer holds it, and the show is in "
                    f"{len(folders)} folders here. Merge them (Tools, Merge show folders), then point Sonarr at the result.")
        target = _remote(folders[0], "sonarr")
        if not target:
            sonarr.rescan_series(series_id=record["id"])
            return (f"Sonarr still looks for {title} in {record.get('path')}. No path mapping turns {folders[0]} into a "
                    "Sonarr path, so point Sonarr at that folder yourself.")
        series_id = int(record["id"])
        record["path"] = target
        sonarr._api("PUT", f"/series/{series_id}", url, key, payload=record, params={"moveFiles": "false"})
        sonarr.rescan_series(series_id=series_id)
        logger.info("Sonarr series %s now points at %s, the kept copy", series_id, target)
        return f"Sonarr now uses the copy you kept: {title} points at {folders[0]}."
    except Exception as exc:
        logger.warning("could not hand the kept copy of tvdb %s to Sonarr: %s", tvdb_id, exc)
        try:
            sonarr.rescan_series(tvdb_id=tvdb_id)
        except Exception:
            pass
        return f"Sonarr could not be pointed at the copy you kept ({exc}). Check it in Sonarr."


def _inside(path, folder):
    a, b = (os.path.normcase(_clean(value)).replace("\\", "/") for value in (path, folder))
    return bool(b) and (a == b or a.startswith(b.rstrip("/") + "/"))
