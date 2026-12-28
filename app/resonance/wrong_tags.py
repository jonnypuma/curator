"""Albums whose folder says one album and whose title says another (Tools, Wrongly tagged albums).

A tagger that picks the wrong release gives an album the title, year and covers of another one: Dylan's songs under
the title Saved. The folder name is what the download was called, so when the two share no word that matters, somebody
should look. Many of these are right after all (another title in another country, a nickname), so nothing is changed
here: the list opens the album, and Keep remembers that the pair of names is right."""
from __future__ import annotations

import os
import re
import unicodedata
from difflib import SequenceMatcher

from resonance import db

# Words that say nothing about which album it is.
_SMALL = set("the a an of and in on at to for from by with de la le les el los und der die das vs feat ft featuring n o".split())
_RELEASE = set(
    "single singles ep lp cds cdm cdep cd dvd vinyl flac mp3 web promo remaster remastered remasters deluxe edition expanded bonus "
    "disc disk album version retail reissue limited anniversary live remix remixes box set hd 24bit 16bit bit khz vbr v0 320 "
    "320kbps kbps advance import japan japanese uk us eu usa mono stereo original soundtrack ost score music motion picture "
    "volume vol part pt collection bootleg xpost self titled st".split())
_NUMBERS = {word: str(number) for number, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_NUMBERS.update({"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"})
_TYPE_NOTE = re.compile(r"\s*(?:\((?:single|ep|live|compilation|album)\)|\bEP)\s*$", re.I)
_YEAR = re.compile(r"(?:19|20)\d\d")
_DISCS = re.compile(r"\d*(?:cd|dvd|lp|disc|disk)s?\d*")

REASONS = ("twin", "several", "name")


def _fold(text):
    text = unicodedata.normalize("NFKD", str(text or "")).casefold().replace("&", " and ")
    text = re.sub(r"['’`´]", "", "".join(char for char in text if not unicodedata.combining(char)))
    return re.sub(r"[\W_]+", " ", text).strip()


def _words(text):
    return [_NUMBERS.get(word, word) for word in _fold(text).split()]


def _telling(text, artist_words):
    """The words of a name that tell which album it is: no artist, year, disc or release word."""
    return [word for word in _words(text) if word not in _SMALL and word not in _RELEASE and word not in artist_words
            and not _YEAR.fullmatch(word) and not _DISCS.fullmatch(word)]


def _latin(text):
    return any("LATIN" in unicodedata.name(char, "") for char in text if char.isalpha())


def compare(folder, title, artist=""):
    """"differs" when a folder name and an album title share no telling word, so one of them is another album; "same" when
    they agree or are in different alphabets; "unclear" when the folder gives only the artist ("1973 - Dylan")."""
    title = _TYPE_NOTE.sub("", str(title or ""))
    whole_folder, whole_title = "".join(_words(folder)), "".join(_words(title))
    if not whole_folder or not whole_title or whole_title in whole_folder or whole_folder in whole_title:
        return "same" if whole_title in whole_folder or not _only_artist(folder, title, artist) else "unclear"
    if any(char.isalpha() for char in whole_folder) and any(char.isalpha() for char in whole_title) \
            and _latin(whole_folder) != _latin(whole_title):
        return "same"
    artist_words = set(_words(artist))
    left, right = _telling(folder, artist_words), _telling(title, artist_words)
    if not right:
        return "same"
    if not left:
        return "unclear"
    joined_left, joined_right = "".join(left), "".join(right)
    if joined_left in joined_right or joined_right in joined_left:
        return "same"
    for word in right:
        if word in left or any(SequenceMatcher(None, word, other).ratio() >= 0.8 for other in left):
            return "same"
    return "differs" if SequenceMatcher(None, joined_left, joined_right).ratio() < 0.6 else "same"


def _only_artist(folder, title, artist):
    artist_words = set(_words(artist))
    return not _telling(folder, artist_words) and bool(_telling(_TYPE_NOTE.sub("", str(title or "")), artist_words))


def other_year(folder, years):
    """The year a folder name gives when the album came out in another one (a year of difference is a late release)."""
    given = [int(year) for year in _YEAR.findall(str(folder or ""))]
    known = [int(year) for year in years if year]
    if len(given) != 1 or not known or any(abs(given[0] - year) <= 1 for year in known):
        return None
    return given[0]


def _folder(path):
    return os.path.basename(str(path or "").rstrip("/\\"))


def _pair(folder, title):
    """What Keep remembers: another title or folder name is a new question."""
    return f"{folder}\n{title}"


def _album_names(album_ids):
    """album id -> the album names in the tags of its songs, one per album (disc notes and case do not count)."""
    found = {}
    if not album_ids:
        return found
    rows = db.fetchall("SELECT album_id::text AS id, album_name AS name FROM tracks WHERE album_id = ANY(%s::uuid[])"
                       " AND COALESCE(album_name, '') <> '' GROUP BY album_id, album_name ORDER BY album_id, count(*) DESC, album_name",
                       (db.uuid_array(album_ids),))
    for row in rows:
        key = " ".join(word for word in _words(row["name"]) if not _DISCS.fullmatch(word) and not word.isdigit()) or _fold(row["name"])
        found.setdefault(row["id"], {}).setdefault(key, row["name"])
    return {album_id: list(names.values()) for album_id, names in found.items()}


def _title_key(row):
    from resonance.fields import norm_name

    return (row["artist_id"], norm_name(_TYPE_NOTE.sub("", str(row["title"] or ""))))


def _twin(row, by_title):
    """Another album with this title and other songs: then this one is tagged as an album it is not."""
    from resonance.quality import share_songs

    for other in by_title.get(_title_key(row)) or []:
        if other["id"] != row["id"] and not share_songs(row, other):
            return other
    return None


def items():
    """{"items", "kept"}: the albums to look at, the surest first, and how many the user said are right.

    A folder that gives only the artist counts when its year is another one, or when another folder has the same
    title with other songs."""
    rows = db.fetchall(
        """
        SELECT al.id::text AS id, al.artist_id::text AS artist_id, ar.name AS artist, al.title, al.path, al.release_year, al.original_year,
               al.total_tracks AS tracks, al.match_tier, al.locked IS TRUE AS locked, al.folder_title_ok
        FROM albums al JOIN artists ar ON ar.id = al.artist_id
        """)
    found, kept, by_title = [], 0, {}
    for row in rows:
        by_title.setdefault(_title_key(row), []).append(row)
    for row in rows:
        folder = _folder(row["path"])
        verdict = compare(folder, row["title"], row["artist"])
        if verdict == "same":
            continue
        row["twin"] = _twin(row, by_title)
        if verdict == "unclear" and not row["twin"] and not other_year(folder, (row["release_year"], row["original_year"])):
            continue
        if row["locked"] or row["folder_title_ok"] == _pair(folder, row["title"]):
            kept += 1
            continue
        found.append(row)
    names = _album_names([row["id"] for row in found])
    result = []
    for row in found:
        twin, several = row["twin"], names.get(row["id"]) or []
        result.append({
            "id": row["id"], "artist": row["artist"], "title": row["title"], "year": row["original_year"] or row["release_year"], "folder": _folder(row["path"]),
            "path": row["path"], "tracks": row["tracks"] or 0, "matched": row["match_tier"] in ("gold", "silver"),
            "reason": "twin" if twin else "several" if len(several) > 1 else "name",
            "twin": _folder(twin["path"]) if twin else "",
            "albums": several[:6] if len(several) > 1 else [], "album_count": len(several),
        })
    result.sort(key=lambda item: (REASONS.index(item["reason"]), _fold(item["artist"]), _fold(item["title"])))
    return {"items": result, "kept": kept}


def keep(ids):
    """These folder names and titles belong together: not listed again until one of them changes."""
    if not ids:
        return 0
    rows = db.fetchall("SELECT id::text AS id, title, path FROM albums WHERE id = ANY(%s::uuid[])", (db.uuid_array(ids),))
    for row in rows:
        db.execute("UPDATE albums SET folder_title_ok = %s WHERE id = %s", (_pair(_folder(row["path"]), row["title"]), row["id"]))
    return len(rows)
