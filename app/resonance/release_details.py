"""Ask MusicBrainz again for the label, catalog number, barcode and status of albums it was too busy for.

An import asks once. When MusicBrainz turned that request away (HTTP 503), nothing asked again, because later
incremental scans only look at new and changed albums. match.fill_stored_release now marks such an album
(albums.release_details_due), and a thread reads the marked ones again, as a job in the Jobs panel.

Albums from before that mark existed are checked one time (check_older): a request covers 100 of them, and only those
MusicBrainz has more for are marked."""
import json
import logging
import os
import threading
import time

from resonance import db

logger = logging.getLogger(__name__)

START_DELAY_SECONDS = 120
PAUSE_SECONDS = 30 * 60
LONGEST_PAUSE_SECONDS = 6 * 3600      # MusicBrainz stays unreachable: ask less and less often
SCAN_WAIT_SECONDS = 15
GIVE_UP_AFTER = 3                     # requests turned away in a row
TITLE = "Reading label and catalog number from MusicBrainz"
CHECK_AT_ONCE = 100
_UNLOCKED = """al.status IS DISTINCT FROM 'IGNORED' AND NOT COALESCE(al.locked, FALSE)
          AND ar.status IS DISTINCT FROM 'IGNORED' AND NOT COALESCE(ar.locked, FALSE)"""


def set_due(album, due):
    """Mark an album row whose details could not be read, or take the mark off."""
    if bool(album.get("release_details_due")) != due:
        db.execute("UPDATE albums SET release_details_due = %s WHERE id = %s", (due, album["id"]))


def _due():
    from resonance.paths import mount_writable

    rows = db.fetchall(
        f"""
        SELECT al.id::text AS id, al.title, al.path, ar.name AS artist_name FROM albums al JOIN artists ar ON ar.id = al.artist_id
        WHERE al.release_details_due AND {_UNLOCKED}
        ORDER BY al.created_at DESC NULLS LAST, al.id
        """
    )
    return [row for row in rows if mount_writable(row["path"])]


def _older(after):
    """Matched albums that lack a label, catalog number or barcode, after this id."""
    return db.fetchall(
        f"""
        SELECT al.id::text AS id, al.musicbrainz_release_id::text AS release_id, al.label, al.catalog, al.barcode
        FROM albums al JOIN artists ar ON ar.id = al.artist_id
        WHERE al.id > %s::uuid AND al.musicbrainz_release_id IS NOT NULL AND NOT al.release_details_due AND {_UNLOCKED}
          AND (COALESCE(btrim(al.label), '') = '' OR COALESCE(btrim(al.catalog), '') = '' OR COALESCE(btrim(al.barcode), '') = '')
        ORDER BY al.id
        """,
        (after,),
    )


def _has_more(album, release):
    from resonance import match

    facts = match._release_facts(release)
    return any(not str(album[column] or "").strip() and facts[key]
               for column, key in (("label", "label"), ("catalog", "catalognumber"), ("barcode", "barcode")))


def _turned_off():
    from resonance import settings

    return settings.load().get("fill_mb_metadata_during_incremental", True) is False


def _scans_first(job, done):
    """A music scan or an import goes first."""
    from resonance import jobs

    while jobs.locked():
        job.update(done, "Waiting for the music scan to finish")
        time.sleep(SCAN_WAIT_SECONDS)


def check_older():
    """Mark the albums MusicBrainz has more for, one time for the whole library. Goes on where it stopped when
    MusicBrainz was busy. Returns how many albums were checked, or None when there was nothing to do."""
    from curator.video import work_track
    from resonance import jobs
    from resonance.paths import atomic_write, config_dir
    from resonance.sources import musicbrainz

    state_file = os.path.join(config_dir(), "release-details-checked.json")
    state = {}
    if os.path.exists(state_file):
        with open(state_file, encoding="utf-8") as handle:
            state = json.load(handle)
    if state.get("done") or _turned_off():
        return None
    rows = _older(state.get("after") or "00000000-0000-0000-0000-000000000000")
    if not rows:
        atomic_write(state_file, json.dumps({"done": True}))
        return None
    job = work_track.Tracked("release-details", "Checking which albums MusicBrainz has more for", len(rows))
    checked = marked = refused = 0
    while checked < len(rows) and refused < GIVE_UP_AFTER:
        _scans_first(job, checked)
        batch = rows[checked:checked + CHECK_AT_ONCE]
        try:
            found = musicbrainz.patient(lambda: musicbrainz.releases_by_id([row["release_id"] for row in batch]))
        except jobs.ScanCancelled:
            break
        except Exception as exc:
            refused += 1
            logger.info("MusicBrainz did not answer about %s albums: %s", len(batch), exc)
            continue
        refused = 0
        releases = {str(item.get("id")): item for item in found}
        more = [row["id"] for row in batch if row["release_id"] in releases and _has_more(row, releases[row["release_id"]])]
        if more:
            db.execute("UPDATE albums SET release_details_due = TRUE WHERE id = ANY(%s::uuid[])", (db.uuid_array(more),))
        checked += len(batch)
        marked += len(more)
        atomic_write(state_file, json.dumps({"done": True} if checked == len(rows) else {"after": batch[-1]["id"]}))
        job.update(checked, f"Checked {checked} of {len(rows)} albums, MusicBrainz has more for {marked}")
    text = f"MusicBrainz has more for {marked} of {_albums(checked)}"
    if checked < len(rows):
        text += f". It was busy, {_albums(len(rows) - checked)} will be checked later"
    job.finish("completed", text, checked)
    return checked


def run_once():
    """Read the marked albums. Returns how many were read, or None when there was nothing to do."""
    from curator.video import work_track
    from resonance import jobs, library, match

    if _turned_off():
        return None
    rows = _due()
    if not rows:
        return None
    library.store_release_ids([row["id"] for row in rows])
    job = work_track.Tracked("release-details", TITLE, len(rows))
    read = filled = failed = refused = 0
    for index, row in enumerate(rows):
        _scans_first(job, index)
        job.update(index, f"{row['artist_name']} — {row['title']} ({index + 1} of {len(rows)})")
        try:
            filled += bool(match.fill_stored_release(row["id"]))
            read, refused = read + 1, 0
        except jobs.ScanCancelled:
            break
        except match.LookupLater:
            refused += 1
            if refused >= GIVE_UP_AFTER:
                break
        except Exception as exc:
            failed += 1
            logger.info("the release details of %s were not stored: %s", row["path"], exc)
    job.finish("completed", _summary(filled, read - filled, failed, len(rows) - read - failed), len(rows))
    return read


def _albums(number):
    return f"{number} album{'' if number == 1 else 's'}"


def _summary(filled, nothing, failed, left):
    parts = [f"Details filled in for {_albums(filled)}"]
    if nothing:
        parts.append(f"MusicBrainz has nothing more for {_albums(nothing)}")
    if failed:
        parts.append(f"{_albums(failed)} could not be saved")
    if left:
        parts.append(f"MusicBrainz was busy, {_albums(left)} will be tried again later")
    return ". ".join(parts)


def start():
    def work():
        time.sleep(START_DELAY_SECONDS)
        pause = PAUSE_SECONDS
        while True:
            try:
                done = [check_older(), run_once()]
                stuck = 0 in done and not any(done)
                pause = min(pause * 2, LONGEST_PAUSE_SECONDS) if stuck else PAUSE_SECONDS
            except Exception:
                logger.exception("could not read the release details that are still missing")
            time.sleep(pause)

    threading.Thread(target=work, name="release-details", daemon=True).start()
