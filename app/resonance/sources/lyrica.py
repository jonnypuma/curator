"""Lyrica, a lyrics service the user runs next to Curator (https://github.com/Wilooper/Lyrica).

When it is set up, Lyrica is asked first for every track; LRCLIB is asked when Lyrica has nothing, or only plain text
while synced lyrics are wanted. Lyrica tries its own sources in turn (lrcmux, NetEase, Megalobiz, YouTube Music,
Musixmatch, Genius); LRCLIB is left out of that list because Curator asks it itself. The address is the Lyrics setting "Lyrica address" or LYRICA_URL.

GET <address>/lyrics/?artist=&song=&timestamps=true&sequence=...&pass=true answers HTTP 200 with
{"status": "success", "data": {"source", "lyrics", "timed_lyrics": [{"text", "start_time" (ms), ...}]}} or
{"status": "error", ...} when nothing was found.
"""
import logging
import os
import re
import threading
import time

from resonance import settings
from resonance.sources.pace import Gate

logger = logging.getLogger(__name__)

# Lyrica's own default limit is 60 requests a minute per client; stay well under it.
_gate = Gate(1.5)
# A Lyrica that cannot be reached is not asked again for a while, so a lyrics download does not wait on it per track.
_DOWN_SECONDS = 300
_down = {"until": 0.0, "lock": threading.Lock()}

_answer = threading.local()

SOURCES = ("lrcmux", "netease", "megalobiz", "youtube", "musixmatch", "genius", "lrclib", "apple_music")
DEFAULT_SOURCES = "lrcmux,netease,megalobiz,youtube,musixmatch,genius"
_TIMESTAMP = re.compile(r"^\s*(\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\])+\s*")
_SECTION = re.compile(r"^\s*\[(?!\d{1,3}:\d{2})[^\]\n]{1,60}\]\s*$")


def address():
    value = (settings.load().get("lyrica_url") or os.environ.get("LYRICA_URL") or "").strip().rstrip("/")
    return value if value.startswith(("http://", "https://")) else ""


def enabled():
    return bool(address())


def clean_sources(value):
    """The setting's list of Lyrica sources: known names only, in the user's order, without repeats."""
    names = []
    for part in re.split(r"[,\s]+", str(value or "").lower()):
        if part in SOURCES and part not in names:
            names.append(part)
    return ",".join(names)


def _stamp(ms):
    ms = max(0, int(ms or 0))
    minutes, rest = divmod(ms, 60000)
    return f"[{minutes:02d}:{rest / 1000:05.2f}]"


def _without_section_labels(text):
    """Genius marks the parts of a song on lines of their own ("[Verse 1]", "[Chorus: Freddie Mercury]"). They are
    not sung, so they are left out; a part that is only a label ("[Guitar Solo]") leaves one blank line."""
    lines = [line for line in text.splitlines() if not _SECTION.match(line)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _from_reply(data):
    if not isinstance(data, dict) or data.get("status") != "success":
        return None
    found = data.get("data") or {}
    if not isinstance(found, dict):
        return None
    synced = ""
    timed = [line for line in (found.get("timed_lyrics") or []) if isinstance(line, dict)]
    if timed and all(isinstance(line.get("start_time"), (int, float)) for line in timed):
        synced = "\n".join(f"{_stamp(line['start_time'])}{str(line.get('text') or '').strip()}" for line in timed)
    text = _without_section_labels(str(found.get("lyrics") or "").strip())
    if text and not synced and all(_TIMESTAMP.match(line) for line in text.splitlines() if line.strip()):
        synced = text
    plain = "\n".join(_TIMESTAMP.sub("", line).rstrip() for line in text.splitlines()).strip() if text else ""
    if not plain and synced:
        plain = "\n".join(_TIMESTAMP.sub("", line).rstrip() for line in synced.splitlines()).strip()
    if not synced and not plain:
        return None
    return {
        "synced": synced,
        "plain": plain,
        "instrumental": bool(found.get("instrumental")),
        "source": str(found.get("source") or "").strip(),
    }


def _ask(base, sources, artist, title):
    """(lyrics or None, error text or ""). Raises nothing."""
    import requests

    from resonance.sources.client import _call

    url = base + "/lyrics/"
    params = {"artist": artist, "song": title, "timestamps": "true"}
    if sources:
        params["sequence"] = sources
        params["pass"] = "true"
    _gate.acquire()
    try:
        # Lyrica tries its sources one after another and gives up after 60 seconds.
        response = _call(url, lambda session: session.get(url, params=params, timeout=70))
    except requests.RequestException as exc:
        return None, f"Lyrica at {base} could not be reached ({exc.__class__.__name__})"
    if response.status_code != 200:
        return None, f"Lyrica answered HTTP {response.status_code}"
    try:
        data = response.json()
    except ValueError:
        return None, "Lyrica's answer was not JSON. Is the address right?"
    return _from_reply(data), ""


def fetch(artist, title):
    """Lyrics from Lyrica, or None when it is not set up, not reachable or found nothing."""
    base = address()
    if not base or not artist or not title:
        return None
    _answer.failed = True
    with _down["lock"]:
        if time.monotonic() < _down["until"]:
            return None
    sources = clean_sources(settings.load().get("lyrica_sources") or DEFAULT_SOURCES)
    found, error = _ask(base, sources, artist, title)
    _answer.failed = bool(error)
    if error and "could not be reached" in error:
        with _down["lock"]:
            _down["until"] = time.monotonic() + _DOWN_SECONDS
        logger.warning("%s; not asked again for %s minutes", error, _DOWN_SECONDS // 60)
    elif error:
        logger.info("%s for %s - %s", error, artist, title)
    return found


def no_answer():
    """True when Lyrica could not be asked for this thread's last song, or failed on it."""
    return bool(getattr(_answer, "failed", False))


def test(url=None, sources=None):
    """The Settings window's Test button: ask Lyrica for one well-known song with the address and sources typed
    there (saved or not), and say what came back."""
    from resonance.errors import AppError

    base = str(url if url is not None else address()).strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = "http://" + base
    if not base:
        raise AppError("Enter the Lyrica address first, for example http://lyrica:7860.", 400)
    names = clean_sources(sources if sources is not None else settings.load().get("lyrica_sources")) or DEFAULT_SOURCES
    began = time.monotonic()
    found, error = _ask(base, names, "Queen", "Bohemian Rhapsody")
    seconds = time.monotonic() - began
    if error:
        raise AppError(error, 502)
    if not found:
        raise AppError(f"Lyrica answered, but none of its sources ({names.replace(',', ', ')}) had lyrics for "
                       "Queen - Bohemian Rhapsody. Check the source list and Lyrica's log.", 502)
    with _down["lock"]:
        _down["until"] = 0.0
    kind = "synced" if found.get("synced") else "plain text"
    source = found.get("source") or "an unnamed source"
    return {"message": f"Lyrica works: {kind} lyrics for Queen - Bohemian Rhapsody from {source} in {seconds:.1f} s."}
