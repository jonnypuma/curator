"""What Tools, Needs attention shows and the page cannot count by itself.

The counts of movies, shows and sets come from the page: it has those lists, and its own filters give the number the
opened filter then shows."""
import logging

logger = logging.getLogger(__name__)

# The music filters (library.filter_counts) that stand for a problem or a choice.
_MUSIC = ("corrupt", "prune-held", "unmatched", "duplicates", "case-folders", "upgrade", "nfo-changes")


def _connections():
    from resonance import connections

    return [{"name": connections.label(name), "message": item["message"]}
            for name, item in sorted(connections.snapshot().items()) if name != "last.fm"]        # a second key for lastfm


def _updates():
    from curator import library_queue

    return len(library_queue.failed_snapshot())


def _no_match():
    from curator.video import store

    movies, shows = store.needs_match_counts()
    return {"movies": movies, "tv": shows}


def _music():
    from resonance import library

    counts = library.filter_counts()
    return {name: counts.get(name, 0) for name in _MUSIC}


def _twin_shows():
    from curator.video import show_merge

    return len(show_merge.sets())


def _split_albums():
    from resonance import split_albums

    return len(split_albums.groups())


def _left_out():
    from curator.video import left_out

    return len(left_out.items())


def _editions():
    from curator.video import wrong_editions

    return len(wrong_editions.items()["items"])


def _wrong_tags():
    from resonance import wrong_tags

    return len(wrong_tags.items()["items"])


_PARTS = {"connections": _connections, "updates": _updates, "nomatch": _no_match, "music": _music, "twins": _twin_shows,
          "split": _split_albums, "leftout": _left_out, "editions": _editions, "wrongtags": _wrong_tags}


def counts():
    """{part: what it found}. A part that fails is null, and the others are still shown."""
    found = {}
    for name, part in _PARTS.items():
        try:
            found[name] = part()
        except Exception:
            logger.exception("could not count %s for Needs attention", name)
            found[name] = None
    return found
