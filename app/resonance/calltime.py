"""Where the time of one album or artist goes: the calls to each site, the waits for its request limit, fpcalc.

A scan step opens a tally around one album (`with calltime.tally() as spent:`) and the sources note into it: the
shared client and AllMusic per site (`sources/client.py`, `sources/allmusic.py`), MusicBrainz per call
(`sources/musicbrainz.py`, its own rate limit inside musicbrainzngs), fpcalc and AcoustID per file
(`sources/fingerprint.py`). The tally belongs to the thread that opened it, so the metadata stage's workers each keep
their own. Work done on other threads is not counted and shows as "other".
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from urllib.parse import urlparse

_local = threading.local()

# Host suffix -> the name the log uses.
_SITES = (
    ("musicbrainz.org", "MusicBrainz"),
    ("coverartarchive.org", "Cover Art Archive"),
    ("archive.org", "Internet Archive"),
    ("acoustid.org", "AcoustID"),
    ("audioscrobbler.com", "Last.fm"),
    ("last.fm", "Last.fm"),
    ("fanart.tv", "Fanart.tv"),
    ("deezer.com", "Deezer"),
    ("dzcdn.net", "Deezer images"),
    ("theaudiodb.com", "TheAudioDB"),
    ("lrclib.net", "LRCLIB"),
    ("wikipedia.org", "Wikipedia"),
    ("wikidata.org", "Wikidata"),
    ("wikimedia.org", "Wikimedia"),
    ("allmusic.com", "AllMusic"),
)

# Shown last, after the sites (slowest first): these are not sites.
_LOCAL = ("Fingerprints",)


def site(url):
    host = (urlparse(url or "").hostname or "").lower()
    for suffix, name in _SITES:
        if host == suffix or host.endswith("." + suffix):
            return name
    return host or "other site"


class Tally:
    def __init__(self):
        self.began = time.monotonic()
        self.parts = {}            # name -> [calls, seconds, waiting]

    def add(self, name, seconds=0.0, waiting=0.0, calls=1):
        part = self.parts.setdefault(name, [0, 0.0, 0.0])
        part[0] += calls
        part[1] += max(0.0, seconds)
        part[2] += max(0.0, waiting)

    def total(self):
        return time.monotonic() - self.began

    def text(self, total=None):
        """'38.2s: Fingerprints 6 files 24.1s · MusicBrainz 9 calls 11.3s (waiting 7.9s) · other 1.1s'."""
        total = self.total() if total is None else total
        shown = []
        counted = 0.0
        for name, (calls, seconds, waiting) in sorted(self.parts.items(), key=lambda item: -item[1][1]):
            counted += seconds
            if seconds < 0.05:
                continue
            unit = ("file" if calls == 1 else "files") if name in _LOCAL else ("call" if calls == 1 else "calls")
            piece = f"{name} {calls} {unit} {seconds:.1f}s"
            if waiting >= 0.1:
                piece += f" (waiting {waiting:.1f}s)"
            shown.append(piece)
        other = total - counted
        if other >= 0.1:
            shown.append(f"other {other:.1f}s")
        return f"{total:.1f}s" + (": " + " · ".join(shown) if shown else "")


@contextmanager
def tally():
    """Count the calls made on this thread inside the block."""
    previous = getattr(_local, "tally", None)
    current = Tally()
    _local.tally = current
    try:
        yield current
    finally:
        _local.tally = previous


def note(name, seconds=0.0, waiting=0.0, calls=1):
    current = getattr(_local, "tally", None)
    if current is not None:
        current.add(name, seconds, waiting, calls)


@contextmanager
def timed(name):
    """Note the time of the block under name (one call or file)."""
    began = time.monotonic()
    try:
        yield
    finally:
        note(name, time.monotonic() - began)


def active():
    return getattr(_local, "tally", None) is not None
