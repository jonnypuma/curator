"""Finished rows of the big library lists, kept as JSON until something behind them changes.

Building the movie, TV and music lists reads every track list of every file and turns tens of thousands of rows into
JSON, although hardly any of them changed since the last time. A list is therefore put together from finished rows:
one light query gives each row's id and its version, and only rows whose version is new are built again.

The version comes from Postgres itself (xmin and ctid, which every write to a row changes), taken from every table row
the finished row is made of. So no code that writes has to tell this module anything, and a change made in any part of
Curator, or by hand in the database, is seen on the next load.
"""
import json
import logging
import threading
import time

logger = logging.getLogger(__name__)


class KeptRows:
    def __init__(self, name):
        self.name = name
        self._lock = threading.Lock()       # a second load waits for the first instead of building the same rows
        self._rows = {}                     # id -> (version, the finished row as JSON bytes, or None when it is left out)
        self._stamp = None

    def join(self, order, build, stamp=None):
        """The list as JSON bytes. order: [(id, version)] in list order. build(ids) returns {id: finished row}; an id it
        leaves out is not listed. stamp: anything outside the database the rows depend on; a new one rebuilds them all."""
        from curator.routes.fast_json import encode

        with self._lock:
            if stamp != self._stamp:
                self._rows.clear()
                self._stamp = stamp
            stale = [(row_id, version) for row_id, version in order if (self._rows.get(row_id) or (None,))[0] != version]
            if stale:
                started = time.monotonic()
                made = build([row_id for row_id, _version in stale])
                for row_id, version in stale:
                    row = made.get(row_id)
                    self._rows[row_id] = (version, None if row is None else encode(row))
                spent = time.monotonic() - started
                if spent > 3.0:
                    logger.info("%s list: %d of %d rows built in %.1fs", self.name, len(stale), len(order), spent)
            if len(self._rows) > len(order):
                listed = {row_id for row_id, _version in order}
                for row_id in [key for key in self._rows if key not in listed]:
                    del self._rows[row_id]
            texts = (self._rows[row_id][1] for row_id, _version in order)
            return b"[" + b",".join(text for text in texts if text is not None) + b"]"


def warm():
    """Build the three lists in the background after a start, so the first page does not wait for all of them."""
    from curator.video import store
    from resonance import library

    for name, build in (("movie", store.movies_json), ("TV", store.shows_json), ("music", library.library_json)):
        try:
            build()
        except Exception:
            logger.exception("the %s list could not be prepared", name)


def start():
    threading.Thread(target=warm, name="library-lists", daemon=True).start()


def version_sql(*aliases):
    """The version of one finished row: the xmin and ctid of each joined table row, '/' between them."""
    return "concat(" + ", '/', ".join(f"{alias}.xmin, {alias}.ctid" for alias in aliases) + ")"


def group_version_sql(*aliases, extra=""):
    """One version for all rows of a group (the episodes of a show): how many, and the sum of a hash of each."""
    row = version_sql(*aliases)
    if extra:
        row = f"concat({row}, '/', {extra})"
    return f"concat(count(*), ':', sum(hashtextextended({row}, 0)))"
