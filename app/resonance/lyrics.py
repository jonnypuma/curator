import os

from resonance import db
from resonance.errors import AppError
from resonance.paths import atomic_write
from resonance.settings import load as load_settings
from resonance.sources import lrclib, lyrica
from resonance.sources.client import host_down, no_answer
from resonance.tags import embedded_lyrics

# How long a song for which nothing was found is left out of the batch download and the scan.
RECHECK_DAYS = 30


def _asking(mode):
    """What a search asks now. After a change here (Lyrica set up, another source) a song is worth asking for again."""
    return f"{mode} {lyrica.clean_sources(load_settings().get('lyrica_sources')) if lyrica.enabled() else '-'}"


def _searched_lately(track, asking):
    from datetime import datetime, timedelta, timezone

    at = track.get("lyrics_checked_at")
    return bool(at) and track.get("lyrics_checked_with") == asking and at > datetime.now(timezone.utc) - timedelta(days=RECHECK_DAYS)


def _inside_enough(mode):
    """The lyrics inside a file that need no search: plain text does not count when synced lyrics are wanted."""
    return ("synced",) if mode == "lrc" else ("synced", "plain")


def _found_on_disk(track, mode):
    """One look at the files of a song the library has no lyrics for, right before it is searched, so a .lrc added
    since the last scan is not overwritten. What is found is stored, and the next download need not look."""
    from resonance.scanner import _lyrics_type

    beside = _lyrics_type(track["file_path"])
    if beside != "none":
        db.execute("UPDATE tracks SET lyrics_type = %s WHERE id = %s", (beside, track["id"]))
        return True
    inside = track.get("lyrics_inside")
    if inside is None and os.path.isfile(track["file_path"]):
        inside = embedded_lyrics(track["file_path"])
        db.execute("UPDATE tracks SET lyrics_inside = %s WHERE id = %s", (inside, track["id"]))
    return inside in _inside_enough(mode)


def albums_to_search(album_ids):
    """(albums with a song to search, number of albums that have all lyrics, songs left out because they were searched
    lately in the albums that are not searched). Answered by the database alone, no folder is read."""
    mode = load_settings()["lyrics_mode"]
    rows = db.fetchall(
        """
        SELECT album_id::text AS id, COUNT(*) FILTER (WHERE recent)::int AS recent, COUNT(*) FILTER (WHERE NOT recent)::int AS wanted
        FROM (
            SELECT album_id,
                   COALESCE(lyrics_checked_with = %s AND lyrics_checked_at > NOW() - make_interval(days => %s), FALSE) AS recent
            FROM tracks
            WHERE album_id = ANY(%s::uuid[])
              AND COALESCE(lyrics_type, 'none') = 'none'
              AND NOT (COALESCE(lyrics_inside, '') = ANY(%s))
              AND lower(COALESCE(tags->>'_instrumental', '')) <> 'true'
        ) songs
        GROUP BY album_id
        """,
        (_asking(mode), RECHECK_DAYS, db.uuid_array(album_ids), list(_inside_enough(mode))),
    )
    found = {row["id"]: row for row in rows}
    wanted = [str(item) for item in album_ids if (found.get(str(item)) or {}).get("wanted")]
    recent = sum(row["recent"] for row in rows if not row["wanted"])
    return wanted, len(album_ids) - len(found), recent


def fetch_album(album_id, only_missing=False, on_progress=None):
    album = db.fetchone("SELECT * FROM albums WHERE id = %s", (album_id,))
    if not album:
        raise AppError("Album not found", 404)
    artist = db.fetchone("SELECT * FROM artists WHERE id = %s", (album["artist_id"],))
    tracks = db.fetchall(
        "SELECT * FROM tracks WHERE album_id = %s ORDER BY disc_number, track_number",
        (album_id,),
    )
    mode = load_settings()["lyrics_mode"]
    written = 0
    skipped = 0
    missing = 0
    unavailable = False
    from_lyrica = 0
    recent = 0
    asking = _asking(mode)
    total = len(tracks)
    for index, track in enumerate(tracks, start=1):
        if on_progress:
            on_progress(f"lyrics {index} of {total}: {track.get('title') or 'untitled'}")
        tags = track.get("tags") or {}
        if only_missing:
            if (track.get("lyrics_type") or "none") != "none" or track.get("lyrics_inside") in _inside_enough(mode):
                skipped += 1
                continue
            if _searched_lately(track, asking):
                recent += 1
                continue
        if tags.get("_instrumental") is True or str(tags.get("_instrumental")).lower() == "true":
            skipped += 1
            continue
        if only_missing and _found_on_disk(track, mode):
            skipped += 1
            continue
        track_artist = track.get("artist_name") or (artist["name"] if artist else "")
        # Lyrica first when it is set up; LRCLIB when Lyrica has nothing, or only plain text while synced is wanted.
        result = lyrica.fetch(track_artist, track.get("title")) if lyrica.enabled() else None
        answered = not (lyrica.enabled() and lyrica.no_answer())
        if result and not _good_enough(result, mode):
            if on_progress:
                on_progress(f"lyrics {index} of {total}: {track.get('title') or 'untitled'} (asking LRCLIB)")
        if result and _good_enough(result, mode):
            from_lyrica += 1
        else:
            other = lrclib.fetch(
                track_artist,
                track.get("title"),
                track.get("album_name") or album["title"],
                track.get("duration_seconds"),
            )
            answered = answered and not no_answer()
            if not other and not result and host_down("https://lrclib.net/") and not lyrica.enabled():
                unavailable = True
                break
            if other and (not result or (other.get("synced") or "").strip() or other.get("instrumental")):
                result = other
            elif result:
                from_lyrica += 1
        if answered and (not result or result.get("instrumental")):
            db.execute("UPDATE tracks SET lyrics_checked_at = NOW(), lyrics_checked_with = %s WHERE id = %s", (asking, track["id"]))
        if not result or result.get("instrumental"):
            if result and result.get("instrumental"):
                tags = dict(tags)
                tags["_instrumental"] = True
                from psycopg.types.json import Json

                db.execute("UPDATE tracks SET tags = %s, lyrics_type = 'none' WHERE id = %s", (Json(tags), track["id"]))
                skipped += 1
            else:
                missing += 1
            continue
        stem = os.path.splitext(track["file_path"])[0]
        synced = (result.get("synced") or "").strip()
        plain = (result.get("plain") or "").strip()
        if mode == "lrc" and synced:
            atomic_write(stem + ".lrc", synced + "\n")
            lyrics_type = "lrc"
        elif plain or synced:
            atomic_write(stem + ".txt", (plain or synced) + "\n")
            lyrics_type = "txt"
        else:
            missing += 1
            continue
        db.execute("UPDATE tracks SET lyrics_type = %s WHERE id = %s", (lyrics_type, track["id"]))
        written += 1
    if unavailable:
        missing = max(0, len(tracks) - written - skipped)
    return {"written": written, "skipped_instrumental": skipped, "missing": missing, "unavailable": unavailable,
            "from_lyrica": from_lyrica, "recent": recent}


def _good_enough(result, mode):
    """Lyrics that need no second source: synced ones, or any text when plain text is chosen."""
    if (result.get("synced") or "").strip():
        return True
    return mode != "lrc" and bool((result.get("plain") or "").strip())


def download_summary(written, albums, counts):
    """The closing line of a lyrics download, shown in the Jobs panel and as the notice on the page."""
    noun = "album" if albums == 1 else "albums"
    parts = [f"Lyrics: saved {written} for {albums} {noun}"]
    if counts.get("missing"):
        where = "Lyrica or LRCLIB" if lyrica.enabled() else "LRCLIB"
        parts.append(f"{counts['missing']} track{'s' if counts['missing'] != 1 else ''} not found on {where}")
    if counts.get("from_lyrica"):
        parts.append(f"{counts['from_lyrica']} from Lyrica")
    if counts.get("complete"):
        parts.append(f"{counts['complete']} {'album' if counts['complete'] == 1 else 'albums'} already had lyrics")
    if counts.get("recent"):
        parts.append(f"{counts['recent']} track{'s' if counts['recent'] != 1 else ''} skipped, not found less than {RECHECK_DAYS} days ago")
    if counts.get("failed"):
        parts.append(f"{counts['failed']} failed" + (" (LRCLIB could not be reached)" if counts.get("unreachable") else ""))
    return ", ".join(parts)


def start_download(album_ids=None, artist_ids=None):
    """Queue a lyrics-only search and download for albums (and every album of the artists). Tracks that already have
    lyrics are skipped. Returns (job, started); started is False when a lyrics download is already running."""
    import threading

    from resonance import artwork, jobs, library

    ids = []
    seen = set()

    def add(value):
        album_id = str(library.require_uuid(value))
        if album_id not in seen:
            seen.add(album_id)
            ids.append(album_id)

    for item in album_ids or []:
        add(item)
    artists = [str(library.require_uuid(item)) for item in (artist_ids or [])]
    if artists:
        for row in db.fetchall(
            "SELECT id FROM albums WHERE artist_id = ANY(%s::uuid[]) ORDER BY title", (db.uuid_array(artists),)
        ):
            add(row["id"])
    if not ids:
        raise AppError("Select at least one album or artist")
    running = db.fetchone(
        "SELECT * FROM work_jobs WHERE kind = 'missing-lyrics' AND status = 'running' ORDER BY started_at DESC LIMIT 1"
    )
    if running:
        return running, False
    asked_for = len(ids)
    ids, complete, recent = albums_to_search(ids)
    row = jobs.begin_work("missing-lyrics", f"Searching and downloading lyrics for {len(ids)} albums", len(ids))
    from resonance import job_resume

    job_resume.remember(row["id"], "missing-lyrics", ids)

    def run():
        labels = artwork._labels_for(ids, "albums")
        order = [labels.get(album_id, "Album") for album_id in ids]
        done = []
        written = 0
        counts = {"missing": 0, "complete": complete, "recent": recent, "failed": 0, "unreachable": False}
        if asked_for > len(ids):
            done.append(f"Not searched — {asked_for - len(ids)} of {asked_for} albums have nothing left to look for")
        try:
            for index, album_id in enumerate(ids, start=1):
                label = order[index - 1]
                queued = order[index:]
                working = f"Working — {label} ({index} of {len(ids)})"
                jobs.touch_work(row["id"], index - 1, working, artwork._queue_log(working, done, queued))
                try:
                    result = fetch_album(album_id, only_missing=True)
                    written += int(result.get("written") or 0)
                    counts["missing"] += int(result.get("missing") or 0)
                    counts["recent"] += int(result.get("recent") or 0)
                    counts["from_lyrica"] = counts.get("from_lyrica", 0) + int(result.get("from_lyrica") or 0)
                    if result.get("unavailable"):
                        counts["unreachable"] = True
                        counts["failed"] += 1
                        done.insert(0, f"Failed — {label} — LRCLIB is not reachable")
                    elif result.get("written"):
                        done.insert(0, f"Saved — {label} — {result['written']} lyrics, {result.get('missing') or 0} not found")
                    elif result.get("missing"):
                        done.insert(0, f"No lyrics — {label} — {result['missing']} not found")
                    elif result.get("recent"):
                        done.insert(0, f"Skipped — {label} — {result['recent']} not found less than {RECHECK_DAYS} days ago")
                    else:
                        counts["complete"] += 1
                        done.insert(0, f"Already complete — {label}")
                except Exception as exc:
                    counts["failed"] += 1
                    done.insert(0, f"Failed — {label} — {exc}")
                jobs.touch_work(row["id"], index, f"Finished {index} of {len(ids)}", artwork._queue_log("", done, queued))
            jobs.finish_work(
                row["id"], "completed", download_summary(written, asked_for, counts), len(ids),
                artwork._queue_log("", done, []),
            )
        except Exception as exc:
            jobs.finish_work(row["id"], "failed", str(exc)[:300], log=artwork._queue_log("", done, []))

    threading.Thread(target=run, name="missing-lyrics", daemon=True).start()
    return row, True
