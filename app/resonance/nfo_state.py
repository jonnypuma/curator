"""Keep albums.nfo_stale, artists.nfo_stale and the nfo_differs of movies, sets, shows, seasons and episodes current:
whether the .nfo differs from the library.

A change to an album, its tracks or its artist sets the answer to NULL (triggers in schema.sql). This works out the
NULL ones in the background, a few seconds after the change, so the NFO changes pill, the filter and its count read
what is stored. A file is read only when the fingerprint of what was last written moved.
"""
import logging
import threading

from resonance import db

logger = logging.getLogger(__name__)

PAUSE_SECONDS = 10
BATCH = 100
# Between two batches, and before the first one after a start: the pass after an update covers the whole library and
# must not hold up the pages and the start itself.
BREATHE_SECONDS = 0.5
START_DELAY_SECONDS = 60
_wake = threading.Event()


def settle(limit=BATCH):
    """Work out up to limit albums and limit artists whose answer is not known. Returns how many were done."""
    from resonance import library

    done = 0
    albums = db.fetchall("SELECT id, has_nfo FROM albums WHERE nfo_stale IS NULL AND has_nfo LIMIT %s", (limit,))
    if albums:
        library._attach_album_nfo_stale([dict(row) for row in albums], inline=None)
        done += len(albums)
    artists = db.fetchall("SELECT id, has_nfo FROM artists WHERE nfo_stale IS NULL AND has_nfo LIMIT %s", (limit,))
    if artists:
        library._attach_artist_nfo_stale([dict(row) for row in artists], inline=None)
        done += len(artists)
    return done + settle_video(limit)


def settle_video(limit=BATCH):
    """The same for movies, sets, shows, seasons and episodes (nfo_differs)."""
    from curator.video import nfo_digest

    done = 0
    for table in ("movies", "movie_sets", "tv_shows", "tv_seasons", "tv_episodes"):
        ids = [row["id"] for row in db.fetchall(
            f"SELECT id FROM {table} WHERE nfo_differs IS NULL AND nfo_path IS NOT NULL LIMIT %s", (limit,))]
        if not ids:
            continue
        rows = list(nfo_digest._full_rows(table, ids).values())
        for row in rows:
            row["nfo_differs"] = None
        nfo_digest.apply(table, rows, inline=None)
        done += len(ids)
    return done


def wake():
    """Look now rather than at the next pause, after a change that should show at once."""
    _wake.set()


def start():
    import time

    def work():
        time.sleep(START_DELAY_SECONDS)
        while True:
            try:
                total = 0
                while True:
                    done = settle()
                    total += done
                    if done < BATCH:
                        break
                    time.sleep(BREATHE_SECONDS)
                if total > BATCH:
                    logger.info("worked out whether the .nfo differs from the library for %s items", total)
            except Exception:
                logger.exception("could not work out which .nfo files differ from the library")
            _wake.wait(PAUSE_SECONDS)
            _wake.clear()

    threading.Thread(target=work, name="nfo-state", daemon=True).start()
