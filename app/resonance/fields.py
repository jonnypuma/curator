import re
from uuid import UUID

from resonance.errors import AppError

RELEASE_TYPES = {"album", "single", "ep", "compilation", "live", "unknown"}

FILE_MAP = {
    "title": "title",
    "artist_name": "artist",
    "album_name": "album",
    "albumartist": "albumartist",
    "artists": "artists",
    "albumartists": "albumartists",
    "artistsort": "artistsort",
    "albumartistsort": "albumartistsort",
    "genre": "genre",
    "year": "date",
    "track_number": "tracknumber",
    "disc_number": "discnumber",
    "composer": "composer",
    "conductor": "conductor",
    "bpm": "bpm",
    "initialkey": "initialkey",
    "replaygain_track_gain": "replaygain_track_gain",
    "comment": "comment",
    "musicbrainz_track_id": "musicbrainz_trackid",
    "musicbrainz_recordingid": "musicbrainz_recordingid",
    "musicbrainz_albumid": "musicbrainz_albumid",
    "musicbrainz_release_group_id": "musicbrainz_releasegroupid",
    "musicbrainz_artistid": "musicbrainz_artistid",
}

EDITOR_FIELDS = list(FILE_MAP.keys())
UUID_FIELDS = {
    "musicbrainz_track_id",
    "musicbrainz_recordingid",
    "musicbrainz_albumid",
    "musicbrainz_release_group_id",
    "musicbrainz_artistid",
}


def clean_text(value, limit=None):
    if value is None:
        return None
    text = str(value).replace("\x00", "").strip()
    if not text:
        return None
    if limit:
        text = text[:limit]
    return text


# Words that end in a full stop without ending the sentence ("St. Joseph", "Mr. Bungle", "vs. Her Space Holiday").
_NOT_A_SENTENCE_END = {"st", "mr", "mrs", "ms", "dr", "jr", "sr", "vs", "no", "vol", "feat", "ft", "etc", "inc", "ltd",
                       "co", "mt", "ft", "approx", "e.g", "i.e", "u.s", "u.k", "a.k.a", "dj"}
_SENTENCE_END = re.compile(r'(?<=[.!?])["”’)]?\s+(?=["“‘(]?[A-Z0-9])')


def sentences(text):
    """Split prose into sentences, keeping abbreviations such as "St." and "vs." inside their sentence."""
    parts, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        before = text[start:match.start()].rstrip('"”’)')
        word = before.rsplit(None, 1)[-1].rstrip(".!?").lower() if before.strip() else ""
        if word in _NOT_A_SENTENCE_END or (len(word) == 1 and word.isalpha()):
            continue                                   # "St. Joseph", "J. Mascis": not the end of a sentence
        parts.append(text[start:match.start()].strip() + text[match.start():match.end()].rstrip())
        start = match.end()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return [part.strip() for part in parts if part.strip()]


def readable_text(value, limit=20000, paragraph=600):
    """A biography or review that reads: paragraphs kept where the source has them, a wall of text broken into
    paragraphs of a few sentences, and a text that is too long cut at the end of a sentence instead of mid-word."""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    blocks = [re.sub(r"[ \t]*\n[ \t]*", " ", block).strip() for block in re.split(r"\n\s*\n", text)]
    blocks = [block for block in blocks if block]
    if len(blocks) == 1 and "\n" not in text.strip() and len(text) > paragraph + 200:
        grouped, current = [], ""
        for sentence in sentences(blocks[0]):
            if current and len(current) + len(sentence) > paragraph:
                grouped.append(current)
                current = sentence
            else:
                current = f"{current} {sentence}".strip()
        if current:
            grouped.append(current)
        blocks = grouped
    out = "\n\n".join(blocks)
    if limit and len(out) > limit:
        kept, size = [], 0
        for block in out.split("\n\n"):
            parts = sentences(block)
            whole = []
            for sentence in parts:
                if size + len(sentence) + 2 > limit:
                    break
                whole.append(sentence)
                size += len(sentence) + 1
            if whole:
                kept.append(" ".join(whole))
                size += 1
            if len(whole) < len(parts):
                break
        out = "\n\n".join(kept) if kept else out[:limit].rsplit(" ", 1)[0] + " …"
    return out.strip()


def genre_name(value):
    """A genre label. Bare ID3 genre numbers such as 17 are not names."""
    text = clean_text(value, 80)
    if not text or text.isdigit():
        return ""
    return text


# MusicBrainz "tags" are free text that any user can add: genres, but also countries, languages, moods, notes to self
# ("_private tag 1", "_edit") and the names of services. These are never genres.
NOT_A_GENRE = frozenset({
    "seen live", "favorites", "favourites", "favorite", "favourite", "my favorite", "my favourite",
    "under 2000 listeners", "albums i own", "spotify", "english", "british", "american", "japanese", "japan",
    "german", "french", "uk", "usa", "check", "owned",
})


def genre_tags(items, limit=8):
    """The genre names in a MusicBrainz tag list, the most agreed on first.

    Each tag carries the number of users who gave it. The list comes sorted by name, so taking the first few gave
    "_private Tag 1, Ambient, Dissonant, English" for a band whose top tags are Drone and Doom Metal. A tag that does
    not start with a letter or a digit, one voted down to nothing, and the words in NOT_A_GENRE are left out."""
    found = []
    for position, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        name = clean_text(item.get("name"))
        if not name or not name[0].isalnum() or name.isdigit() or name.lower() in NOT_A_GENRE:
            continue
        try:
            votes = int(item.get("count", 1))
        except (TypeError, ValueError):
            votes = 1
        if votes <= 0:
            continue
        found.append((-votes, position, genre_label(name)))
    names = []
    for _votes, _position, label in sorted(found):
        if label.lower() not in {existing.lower() for existing in names}:
            names.append(label)
    return names[:limit] if limit else names


def genre_label(value):
    """Capitalize the first letter of each word in a genre name."""
    text = clean_text(value)
    if not text:
        return ""
    return " ".join(word[:1].upper() + word[1:] for word in text.split())


def website_url(value):
    """A website address. A bare domain gets https://."""
    text = clean_text(value, 500)
    if not text or text.lower() in {"null", "none"}:
        return ""
    if text.startswith(("http://", "https://")):
        return text
    if "." in text and " " not in text:
        return "https://" + text.lstrip("/")
    return ""


def year_from(value):
    if value is None or value == "":
        return None
    match = re.search(r"(?:19|20)\d{2}", str(value))
    if not match:
        return None
    year = int(match.group(0))
    if year < 1000 or year > 3000:
        return None
    return year


def leading_int(value, default=None):
    if value is None or value == "":
        return default
    match = re.search(r"\d+", str(value))
    if not match:
        return default
    return int(match.group(0))


def opt_uuid(value, field):
    if value is None or str(value).strip() == "":
        return None
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, AttributeError) as exc:
        raise AppError(f"{field} must be a UUID", 400) from exc


def opt_uuid_loose(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        return str(UUID(str(value).strip()))
    except (ValueError, AttributeError):
        return None


def mbid_list(value):
    """Every MusicBrainz id in a tag, including a collaboration stored as several ids."""
    parts = []
    if isinstance(value, (list, tuple)):
        for item in value:
            parts.extend(str(item or "").split(";"))
    else:
        parts = str(value or "").split(";")
    found = []
    for part in parts:
        item = opt_uuid_loose(part)
        if item and item not in found:
            found.append(item)
    return found


# Picard joins several artist names with a semicolon. Slash is a path separator
# and appears inside names such as AC/DC. Pipe is illegal in a Windows filename.
ARTIST_SEPARATOR = "; "
HYPHEN_KEYS = {
    "album",
    "title",
    "artist",
    "artists",
    "artistsort",
    "albumartist",
    "albumartists",
    "albumartistsort",
}


def ascii_hyphen(value):
    """Replace Unicode HYPHEN (U+2010) with ASCII HYPHEN-MINUS (U+002D)."""
    if value is None:
        return None
    return str(value).replace("\u2010", "-")


# What a folder that holds one disc of an album is called. CD 1, Disc 2 and Disk 3 are the usual ones. Lidarr names
# such a folder after the medium ("{Medium Format} {medium:00}"), so a download is Digital Media 01 and a record Vinyl 01.
# Without these a two-disc album in Digital Media1 and Digital Media2 was read as two albums that looked like copies.
DISC_WORDS = (r"(?:cd|disc|disk|digital[ ._-]?media|media|medium|vinyl|\d+\\?\"?[ ._-]?vinyl|lp|cassette|tape|hybrid[ ._-]?sacd|sacd"
              r"|hdcd|cd-?r|enhanced[ ._-]?cd|dvd(?:-?audio|-?video)?|blu-?ray(?:[ ._-]?audio)?|minidisc|dat|usb)")
# A whole folder name may also be the short form D1 or D 2. Inside a longer name a lone d means nothing.
DISC_FOLDER = re.compile(rf"^(?:{DISC_WORDS}|d)[ ._-]*0*(\d+)$", re.IGNORECASE)
DISC_IN_NAME = re.compile(rf"{DISC_WORDS}[ ._-]*0*(\d+)", re.IGNORECASE)


def disc_folder_number(name):
    """The disc number a folder name gives ("Digital Media 02" is 2), or None when it is not a disc folder."""
    match = DISC_FOLDER.match(str(name or "").strip())
    return int(match.group(1)) if match else None


_DISC_IN_ALBUM = re.compile(
    r"(?:\s*[\(\[]\s*(?:cd|disc|disk)\s*0*\d+\s*[\)\]]|\s+-\s+(?:cd|disc|disk)\s*0*\d+|\s+(?:cd|disc|disk)\s*0*\d+)\s*$",
    re.IGNORECASE,
)


def album_title_without_disc(title):
    """Drop a trailing disc marker so every disc keeps the same album name."""
    text = str(title or "").strip()
    cleaned = _DISC_IN_ALBUM.sub("", text).strip(" -")
    return cleaned or text


def split_artists(value):
    text = str(value or "").replace("\x00", ";").replace(" \\ ", ";").replace(" / ", ";")
    return [part.strip() for part in text.split(";") if part.strip()]


def join_artists(names):
    found = []
    for name in names or []:
        text = str(ascii_hyphen(name) or "").strip()
        if text and text not in found:
            found.append(text)
    return ARTIST_SEPARATOR.join(found)


_EDITION_BRACKET = re.compile(r"(\([^(]*?\)|\[[^[]*?\])")
_EDITION_KEYWORD = re.compile(
    r"\b("
    r"remaster\w*"
    r"|remix\w*"
    r"|mix(?:es)?"
    r"|deluxe"
    r"|expanded"
    r"|anniversary"
    r"|bonus(?:\s+tracks?)?"
    r"|reissue"
    r"|edition"
    r"|version"
    r"|mono"
    r"|stereo"
    r"|clean"
    r"|explicit"
    r"|edit"
    r"|(?:19\d\d|20\d\d)"
    r")\b",
    re.IGNORECASE,
)


def _drop_edition_note(text):
    def _replace(m):
        inner = m.group(0)
        if _EDITION_KEYWORD.search(inner):
            return " "
        return inner

    prev = None
    while prev != text:
        prev = text
        text = _EDITION_BRACKET.sub(_replace, text)
    return text


def norm_name(value):
    """Letters and digits used to compare names. A name that is only punctuation stays.

    Parenthetical notes with edition keywords such as (Remaster) are dropped when
    the rest of the name still has letters. Subtitles such as (Blue Album) stay so
    distinct releases are not grouped as duplicates. Sigur Rós ( ) is the whole
    title, so the parentheses stay.
    """
    original = str(value or "").strip().lower()
    text = _drop_edition_note(original)
    compact = re.sub(r"[^a-z0-9]+", "", text)
    if compact:
        return compact
    return re.sub(r"\s+", "", original)


_TYPE_SUFFIX = re.compile(r"\s*\((album|single|ep|compilation|live)\)\s*$", re.IGNORECASE)
_TYPE_LABELS = {
    "album": "album",
    "single": "single",
    "ep": "EP",
    "compilation": "compilation",
    "live": "live",
}


def title_without_type(title):
    """Drop a trailing release type such as (single) or (EP)."""
    return _TYPE_SUFFIX.sub("", str(title or "")).strip()


def title_with_type(title, album_type, enabled=False):
    """Append a type such as (EP) when that type is selected in settings.

    ``enabled`` may be a bool, which applies to every type, or a mapping of
    album, single, ep, live, and compilation.
    """
    text = str(title or "").strip()
    if not text:
        return text
    kind = release_type(album_type)
    label = _TYPE_LABELS.get(kind)
    if not label:
        return text
    if isinstance(enabled, dict):
        chosen = bool(enabled.get(kind))
    else:
        chosen = bool(enabled)
    if not chosen:
        return text
    base = _TYPE_SUFFIX.sub("", text).strip()
    return f"{base} ({label})"


def release_type(value):
    text = (value or "unknown").strip().lower()
    aliases = {
        "album": "album",
        "single": "single",
        "ep": "ep",
        "compilation": "compilation",
        "live": "live",
        "broadcast": "unknown",
        "other": "unknown",
        "unknown": "unknown",
    }
    return aliases.get(text, "unknown")


def scalar(value):
    if isinstance(value, list):
        parts = [scalar(item) for item in value]
        parts = [item for item in parts if item]
        if not parts:
            return None
        if len(parts) == 1:
            return parts[0]
        return "; ".join(parts)
    return clean_text(value)


def contains_pattern(query):
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def normalize_track_update(body, existing_tags=None):
    if not isinstance(body, dict):
        raise AppError("Expected a JSON object")
    tags = dict(existing_tags or {})
    file_map = {}
    columns = {}
    for field in EDITOR_FIELDS:
        if field not in body and field not in (body.get("tags") or {}):
            continue
        raw = body[field] if field in body else body["tags"].get(field)
        easy = FILE_MAP[field]
        if field == "musicbrainz_artistid":
            text = "" if raw is None else str(raw).strip()
            parts = [part.strip() for part in text.split(";") if part.strip()]
            if any(not opt_uuid_loose(part) for part in parts):
                raise AppError("MusicBrainz artist id must be one or more UUIDs separated by semicolons")
            value = ARTIST_SEPARATOR.join(mbid_list(text)) or None
        elif field in UUID_FIELDS:
            value = opt_uuid(raw, field)
        elif field == "year":
            if raw is None or str(raw).strip() == "":
                value = None
            else:
                value = year_from(raw)
                if value is None:
                    raise AppError("Year must be a four-digit year")
        elif field in {"track_number", "disc_number"}:
            number = leading_int(raw, None)
            if not number or number < 1:
                raise AppError(f"{field.replace('_', ' ')} must be 1 or greater")
            value = number
        else:
            limit = 255 if field in {"title", "artist_name", "album_name", "genre"} else None
            value = clean_text(raw, limit)
        columns[field] = value
        if value is None or value == "":
            tags.pop(easy, None)
            file_map[easy] = ""
        else:
            tags[easy] = str(value)
            file_map[easy] = str(value)
    extra = body.get("extra") if isinstance(body.get("extra"), dict) else {}
    for key, raw in extra.items():
        if not re.fullmatch(r"[A-Za-z0-9_]+", str(key)) or str(key).startswith("_"):
            continue
        value = clean_text(raw)
        if value is None:
            tags.pop(key, None)
            file_map[key] = ""
        else:
            tags[key] = value
            file_map[key] = value
    if "title" in columns and not columns["title"]:
        raise AppError("Title is required")
    return {"columns": columns, "tags": tags, "file_map": file_map}
