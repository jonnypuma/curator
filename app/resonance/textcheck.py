"""Does a biography or a review belong to the artist or album it was found for?

The sources answer a search with their nearest match, which can be another artist, an album or a sandwich chain."""
import json
import logging
import os
import re
import threading
import unicodedata
from difflib import SequenceMatcher

from resonance import db

logger = logging.getLogger(__name__)

_LETTERS = str.maketrans({"ø": "o", "ı": "i", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ß": "ss"})
# Words that say nothing about which artist is meant.
_COMMON = frozenset(
    "the and his her with feat vs von van der den los las band group orchestra ensemble quartet quintet trio sextet "
    "duo project sound team music experience all stars friends various artists".split())
_MUSIC = re.compile(
    r"\b(?:music\w*|bands?|singers?|songs?|songwriter\w*|rapper\w*|albums?|dj|djs|producers?|composers?|guitar\w*|drum\w*|"
    r"pian\w*|vocal\w*|duo|trio|quartet|orchestra|ensemble|rock|jazz|folk|electronic\w*|techno|house|hip hop|punk|soul|funk|blues|reggae|disco|"
    r"pop|indie|hardcore|saxophon\w*|trumpet\w*|violin\w*|cellist|bassist|remixer|record\w*)\b")
# "X is the fourth studio album": the first sentence of an encyclopedia page, split in what it is about and what it says.
_OPENING = re.compile(r"^(?P<subject>(?:[^ ]+ ){1,14}?)(?:is|was|are|were) (?:an?|the) (?P<rest>.*)$")
_WORK = re.compile(
    r"^(?:(?!(?:dj|bands?|singer|musician|composer|producer|duo|trio|group|artist|project|female|male|based|of|for|by|from|"
    r"in|who|whose|known)\b)[^ ]+ ){0,6}?(?:album|song|single|ep|soundtrack|film|movie|novel|television series|tv series|"
    r"video game|game|festival)\b(?! (?:project|music|composer|band|artist|singer|producer))")
_KIND = re.compile(
    r"^(?:[^ ]+ ){0,9}?(?:albums?|eps?|singles?|songs?|soundtrack|bands?|singer|musician|rapper|composer|producer|dj|duo|trio|"
    r"group|guitarist|drummer|pianist|actor|actress|label|film|series|novel|game|festival|residency|city|town|company)\b")
# "Yes are an English progressive rock band": the page of an artist. Of, by and from start the rest of an album's opening.
_PERFORMER = re.compile(
    r"^(?:(?!(?:of|for|by|from|with|in|to|at|on|about|featuring|who|whose|that|which|where)\b)[^ ]+ ){0,9}?(?:band|singer|musician|"
    r"rapper|composer|producer|dj|duo|trio|quartet|quintet|sextet|group|supergroup|troupe|orchestra|ensemble|choir|songwriter|"
    r"guitarist|bassist|drummer|pianist|violinist|cellist|saxophonist|trumpeter|vocalist|actor|actress|conductor|"
    r"(?:musical|music|recording|rock|pop|solo|side|electronica|electronic) (?:project|act|collective|moniker|label|duo)|collective|moniker|"
    r"record label|recording studio|subgenre|genre|slang term)\b"
    r"(?! (?:mix|albums?|eps?|songs?|singles?|recordings?|records?|effort|outing|release|title|set|sessions?|dates?|debut|music|compilation)\b)")
_LISTING = re.compile(
    r"^(?:following is a list|this article \w+|this is an? (?:\w+ ){0,2}list(?:ing)?|this list of|list of)\b|\bdiscography\b|"
    r"^(?:\w+ ){0,3}annual (?:\w+ ){1,3}awards?\b|\breleased (?:\w+ ){1,2}studio albums\b|"
    r"\b(?:released|recorded) (?:more than )?(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|several hundred) (?:\w+ ){0,2}(?:albums?|singles|songs)\b (?!in\b)|"
    r"\b(?:has appeared on more than|recorded songs for)\b")
# "Vangelis, a Greek musician, composer, and record producer, began..."
_APPOSITION = re.compile(
    r"^(?:(?! (?:is|was|are|were|by|from) )[^.,;:\n]){1,60}, (?:an?|the) [^.,;:\n]{0,60}\b(?:band|musician|singer|rapper|composer|producer|duo|trio|group|songwriter|actor|"
    r"actress|politician|writer|author|poet|general|emperor|king|queen|city|town)\b", re.I)
_BRACKETS = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")


def fold(value):
    """Lower case words without accents, punctuation or a leading article."""
    text = re.sub(r"\.{2,}|\u2026", " ", str(value or "").lower())
    text = unicodedata.normalize("NFKD", text.translate(_LETTERS))
    text = "".join(char for char in text if not unicodedata.combining(char)).replace("&", " and ")
    text = " ".join(re.sub(r"[^\w]+|_", " ", re.sub(r"['’`´.]", "", text)).split())
    return re.sub(r"^(?:the|an?) (?=\S)", "", text)


def same_name(left, right):
    left, right = fold(left).replace(" ", ""), fold(right).replace(" ", "")
    return bool(left) and left == right


def same_title(left, right):
    """The same album, with or without a note in brackets such as (Remastered). Volume numbers must agree."""
    numbers = [{item for item in re.findall(r"\d+", fold(title)) if len(item) < 4} for title in (left, right)]
    keys = [fold(_BRACKETS.sub("", str(title or ""))) or fold(title) for title in (left, right)]
    if not all(keys) or numbers[0] != numbers[1]:
        return False
    return keys[0] == keys[1] or SequenceMatcher(None, *keys).ratio() >= 0.9


def names_it(text, name):
    """The text has this name in it: as it is written, or as a person's full name (Peter Dennis Townshend)."""
    words = fold(name).split()
    body = fold(text)
    if not words or not body:
        return False
    joined = "".join(words)
    if len(joined) > 5 and joined in body.replace(" ", ""):
        return True
    # A short name only as words of its own: War is not in "software", Yes not in "eyes". A.C. is in "AC".
    if re.search(r"\b" + " ?".join(re.escape(char) for char in joined) + r"s?\b", body):
        return True
    if len(words) < 2:
        return False
    return re.search(r"\b" + r"\w*(?: \w+){0,4}? ".join(re.escape(word) for word in words) + r"\b", body) is not None


def _telling(name):
    return [word for word in fold(name).split() if len(word) > 2 and word not in _COMMON]


def _has_a_word(text, name):
    """At least one telling word of the name is in the text. A name without one cannot be judged."""
    words = _telling(name)
    body = fold(text)
    return not words or any(re.search(rf"\b{re.escape(word)}" + (r"s?\b" if len(word) < 5 else ""), body) for word in words)


def about_a_work(text):
    """The opening sentence describes an album, a song, a film... instead of an artist."""
    opening = _OPENING.match(" ".join(fold(text).split()[:40]))
    return bool(opening) and _WORK.match(opening.group("rest")) is not None


def about_music(text):
    return _MUSIC.search(fold(text)) is not None


def same_credit(left, right):
    """Two ways to write who made an album: the same name, or one of them is among the artists of the other."""
    if not fold(left) or not fold(right) or same_name(left, right):
        return True
    if SequenceMatcher(None, fold(left), fold(right)).ratio() >= 0.85:
        return True
    return any(re.search(rf"\b{re.escape(fold(one))}\b", fold(other)) for one, other in ((left, right), (right, left)))


def _names_artist(text, artist):
    """The artist, or one of those who share the credit, is named in the text."""
    parts = re.split(r"\s*(?:,|;|/|&|\+|\b(?:and|with|feat|featuring|ft|vs|versus|x)\b\.?)\s*", str(artist or ""), flags=re.I)
    return names_it(text, artist) or any(len(fold(part)) > 1 and names_it(text, part) for part in parts)


def joint_names(artist):
    """The names of the members, for a collaboration. Empty for an artist of its own."""
    from resonance import collab

    found = [str(item.get("name") or "").strip() for item in collab.members(artist)]
    return [name for name in found if name] if len(found) > 1 else []


def fits_biography(text, name, joint=()):
    """False when this is clearly not a text about this artist. A collaboration's is about it or about any
    of its own artists, named in the opening: Frank Sinatra's mentions Nancy Sinatra further down."""
    if not str(text or "").strip():
        return False
    if joint:
        return not about_a_work(text) and (
            names_it(text, name) or any(names_it(" ".join(str(text).split()[:50]), member) for member in joint))
    if names_it(text, name) and not about_a_work(text):
        return True
    return about_music(text) and not about_a_work(text) and _has_a_word(text, name)


_PROSE = frozenset("this it here there these he she".split())
_RECORDING = re.compile(r"\b(?:album|song|single|ep|extended play|soundtrack|compilation|recording|box set|medley)\b")


def fits_review(text, title, artist):
    """False for a text about something else. An encyclopedia page must be about this album, not about its artist, a list,
    a person, a place, or an album of the same name by another artist. Any other text must name the album or the artist."""
    from resonance.fields import title_without_type

    if not str(text or "").strip():
        return False
    words = " ".join(fold(text).split()[:40])
    if _LISTING.search(words) or _APPOSITION.match(str(text).strip()) or "log in to your allmusic account" in words:
        return False
    title = title_without_type(title)
    wanted = list(dict.fromkeys(key for key in (fold(title), fold(_BRACKETS.sub("", str(title or "")))) if key))
    by_artist = _names_artist(text, artist) or _has_a_word(text, (_telling(artist) or [" "])[-1]) and bool(_telling(artist))
    # The title first: "God Is a DJ is a song" must not be read as a page about God.
    start = next((key for key in sorted(wanted, key=len, reverse=True) if words.startswith(f"{key} ")), "")
    opening = _OPENING.match(f"title{words[len(start):]}" if start else words)
    if not opening or not wanted or not start and opening.group("subject").split()[0] in _PROSE:
        return by_artist or any(names_it(text, key) for key in wanted)
    subject, rest = opening.group("subject").strip(), opening.group("rest")
    work = _WORK.match(rest)
    if not work and _PERFORMER.match(rest):
        return False         # the page of an artist: Yes for "(Yes It's) Christmas", and the band itself for its debut
    whole = bool(start) or any(re.search(rf"\b{re.escape(key)}\b", subject) for key in wanted)
    if not by_artist:
        # An actor, a king, a town, a film, or another artist's album. A long title says enough: "The Last Tour on Earth".
        return whole and len(wanted[-1].split()) > 2 and _RECORDING.search(rest) is not None
    if whole or not _KIND.match(rest):
        return True
    # One half of a double release, or a page with a shorter title. Not U2's "War" for "The Best of War".
    halves = [fold(part) for part in re.split(r"\s*(?:/|\u2044| & )\s*", str(title))]
    if subject in halves or re.search(rf"\b{re.escape(subject)}\b", wanted[0]) and len(subject) * 2 >= len(wanted[0]) - 3:
        return True
    return any(len(key) > 5 and key.replace(" ", "") in subject.replace(" ", "") for key in wanted)


def _wrong_texts():
    """Every stored biography and review that belongs to something else."""
    artists = db.fetchall(
        "SELECT id::text AS id, name, path, biography, biography_custom, locked, members, musicbrainz_artist_id, has_nfo "
        "FROM artists WHERE btrim(COALESCE(biography, '')) <> ''")
    wrong = []
    for row in artists:
        if row.get("biography_custom") or row.get("locked"):
            continue
        if not fits_biography(row["biography"], row["name"], joint_names(row)):
            wrong.append({"kind": "artist", "id": row["id"], "name": row["name"], "text": row["biography"],
                          "path": (row.get("path") or "") if row.get("has_nfo") else ""})
    albums = db.fetchall(
        "SELECT al.id::text AS id, al.title, al.review, al.path, al.has_nfo, ar.name AS artist FROM albums al "
        "JOIN artists ar ON ar.id = al.artist_id WHERE btrim(COALESCE(al.review, '')) <> '' AND NOT COALESCE(al.locked, FALSE)")
    for row in albums:
        if not fits_review(row["review"], row["title"], row["artist"]):
            wrong.append({"kind": "album", "id": row["id"], "name": f"{row['artist']} - {row['title']}", "text": row["review"],
                          "path": (row.get("path") or "") if row.get("has_nfo") else ""})
    return wrong


def clear_wrong_once():
    """Empty the biographies and reviews that earlier versions took from the wrong page. Returns how many.

    Runs one time. A biography the user saved, and a locked artist or album, are left alone. What is emptied is kept in
    config/cleared-texts.json, and the next metadata lookup looks again."""
    from resonance.paths import config_dir

    target = os.path.join(config_dir(), "cleared-texts.json")
    if os.path.exists(target):
        with open(target, encoding="utf-8") as handle:
            saved = json.load(handle)
        if not saved.get("files_done"):          # stopped half way: cutting a text that is already gone does nothing
            _clean_files(saved["items"])
            _save(target, saved["items"], True)
        return 0
    wrong = _wrong_texts()
    _save(target, wrong, False)          # the copy first: nothing is emptied when it cannot be written
    for kind, sql in (
        ("artist", "UPDATE artists SET biography = NULL, biography_checked_at = NULL, metadata_checked_at = NULL WHERE id = ANY(%s::uuid[])"),
        ("album", "UPDATE albums SET review = NULL, review_checked_at = NULL WHERE id = ANY(%s::uuid[])"),
    ):
        ids = [item["id"] for item in wrong if item["kind"] == kind]
        if ids:
            db.execute(sql, (ids,))
    # Collaborations that were looked up without result now get the texts of their own artists.
    db.execute("UPDATE artists SET biography_checked_at = NULL, metadata_checked_at = NULL "
               "WHERE members <> '[]'::jsonb AND btrim(COALESCE(biography, '')) = '' AND NOT COALESCE(locked, FALSE)")
    if wrong:
        logger.info("%s biographies and reviews were about something else and have been emptied. They are kept in %s",
                    len(wrong), target)
    _clean_files(wrong)
    _save(target, wrong, True)
    return len(wrong)


def _save(target, items, done):
    with open(f"{target}.tmp", "w", encoding="utf-8") as handle:
        json.dump({"files_done": done, "items": items}, handle, ensure_ascii=False, indent=1)
    os.replace(f"{target}.tmp", target)


def _clean_files(items):
    """Take the same texts out of the .nfo files, or they would be read back. The rest of each file stays as it is."""
    from curator import nfo_remove
    from resonance import library

    def clean(kind, item_id, path, tags, text):
        if not path:
            return
        try:
            nfo_remove.cut_text(kind, path, tags, text)
            (library.read_artist_nfo if kind == "artist" else library.read_album_nfo)(item_id)     # its pill
        except Exception:
            logger.info("the wrong text stays in %s.nfo of %s", kind, path, exc_info=True)

    for item in items:
        if item["kind"] == "album":
            clean("album", item["id"], item["path"], ("review",), item["text"])
            continue
        clean("artist", item["id"], item["path"], ("biography", "artistdesc"), item["text"])
        for album in db.fetchall("SELECT id::text AS id, path FROM albums WHERE artist_id = %s AND has_nfo", (item["id"],)):
            clean("album", album["id"], album["path"], ("artistdesc",), item["text"])


def start():
    """Run the one-time clean-up in the background, so a large library does not hold up the start."""
    def work():
        try:
            clear_wrong_once()
        except Exception:
            logger.exception("could not check the stored biographies and reviews")

    threading.Thread(target=work, name="text-check", daemon=True).start()
