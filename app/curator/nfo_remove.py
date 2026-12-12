"""The bin in the NFO changes window: take one field out of the library and out of its .nfo.

Only the tags of that field are cut from the file. The rest of it, also the fields that still differ, keeps every byte."""
import logging
import os
import re
import shutil
from xml.parsers import expat

from resonance import db
from resonance.errors import AppError

logger = logging.getLogger(__name__)

# Database column -> the tags that hold it, as paths below the root tag.
_VIDEO_TAGS = {
    "title": ("title",), "original_title": ("originaltitle",), "english_title": ("englishtitle",),
    "sort_title": ("sorttitle",), "year": ("year",), "edition": ("edition", "videoassettitle", "videoassetid"),
    "tagline": ("tagline",), "outline": ("outline",), "plot": ("plot",), "overview": ("overview",),
    "runtime_minutes": ("runtime",), "mpaa": ("mpaa",), "certifications": ("certification",),
    "premiered": ("premiered", "releasedate"), "aired": ("aired", "premiered"), "show_status": ("status",),
    "genres": ("genre",), "countries": ("country",), "studios": ("studio",), "tags": ("tag",),
    "directors": ("director",), "writers": ("credits", "writer"),
    "rating": ("ratings", "rating", "votes", "criticrating"), "votes": ("ratings/rating/votes", "votes"),
    "user_rating": ("userrating",), "top250": ("top250",), "original_language": ("originallanguage",),
    "trailer": ("trailer",), "playcount": ("playcount", "watched"), "last_played": ("lastplayed",),
    "display_season": ("displayseason",), "display_episode": ("displayepisode",),
    "resume_position": ("resume",), "resume_total": ("resume",),
}
_VIDEO_IDS = {"imdb_id": "imdb", "tmdb_id": "tmdb", "tvdb_id": "tvdb"}
_ROOTS = {"movie": "movie", "show": "tvshow", "season": "season", "episode": "episodedetails", "set": "set"}
_LISTS = {"genres", "countries", "studios", "tags", "directors", "writers"}
_SEASON_COLUMNS = {"title", "sort_title", "plot", "premiered", "year"}

# Music: field -> (columns to empty, tags).
_ARTIST = {
    "biography": (("biography",), ("biography", "artistdesc")), "sortname": (("sortname",), ("sortname",)),
    "gender": (("gender",), ("gender",)), "disambiguation": (("disambiguation",), ("disambiguation",)),
    "genres": (("genres",), ("genre",)), "style": (("style",), ("style",)), "mood": (("mood",), ("mood",)),
    "years_active": (("years_active",), ("yearsactive",)), "instruments": (("instruments",), ("instruments",)),
    "born": (("born", "origin"), ("born",)), "formed": (("formed",), ("formed",)), "died": (("died",), ("died",)),
    "disbanded": (("disbanded",), ("disbanded",)), "website": (("website",), ("website",)),
    "discogs_url": (("discogs_url",), ("discogs",)), "wikipedia_url": (("wikipedia_url",), ("wikipedia",)),
    "musicbrainz_artist_id": ((), ("musicbrainzartistid",)),
}
_ALBUM = {
    "release_year": (("release_year",), ("year",)), "release_status": (("release_status",), ("releasestatus",)),
    "label": (("label",), ("label",)), "catalog": (("catalog",), ("catalognumber",)),
    "barcode": (("barcode",), ("barcode",)), "country": (("country",), ("country",)),
    "review": (("review",), ("review",)), "style": (("style",), ("style",)), "mood": (("mood",), ("mood",)),
    "theme": (("theme",), ("theme",)), "genres": (("genres",), ("genre",)),
    "allmusic_url": (("allmusic_url",), ("allmusic",)),
    "allmusic_rating": (("allmusic_rating",), ("allmusicrating", "rating")),
    "kodi_rating": (("allmusic_rating",), ("allmusicrating", "rating")),
    "allmusic_user_rating": (("allmusic_user_rating",), ("allmusicuserrating", "userrating")),
    "kodi_userrating": (("allmusic_user_rating",), ("allmusicuserrating", "userrating")),
    "allmusic_votes": (("allmusic_votes",), ("votes",)),
    "musicbrainz_release_id": ((), ("musicbrainzalbumid",)),
    "musicbrainz_release_group_id": ((), ("musicbrainzreleasegroupid",)),
}
# An artist field that is compared in an album.nfo.
_ARTIST_IN_ALBUM = {"biography": ("artistdesc",), "genres": ("genre",),
                    "musicbrainz_artist_id": ("albumartistcredits/musicbrainzartistid",)}


def removable(kind, field, database):
    """Whether this row of the changes list gets a bin. What names or identifies an item cannot be emptied in the
    library, so a title has none, and a MusicBrainz id has one only when just the file holds it."""
    if kind in {"artist", "album"}:
        entry = (_ARTIST if kind == "artist" else _ALBUM).get(field)
        return bool(entry) and (bool(entry[0]) or not str(database or "").strip())
    if kind == "season":
        return field in _SEASON_COLUMNS
    if kind == "set":
        return field in {"original_title", "overview"}
    return kind in _ROOTS and field != "title" and (field in _VIDEO_TAGS or field in _VIDEO_IDS)


def _elements(block):
    """(path below the root, attributes, start, end) in bytes for every tag inside this block of XML."""
    found, stack = [], []
    parser = expat.ParserCreate("utf-8")

    def start(name, attributes):
        stack.append((name.split(":")[-1].lower(), attributes, parser.CurrentByteIndex))

    def end(_name):
        at = parser.CurrentByteIndex
        if block[at:at + 2] == b"</":
            at = block.index(b">", at) + 1
        elif block[at:at + 1] == b"<":          # <tag/>, reported at its start
            at = block.index(b"/>", at) + 2
        name, attributes, begin = stack.pop()
        if stack:
            found.append(("/".join([item[0] for item in stack[1:]] + [name]), attributes, begin, at))

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.Parse(block, True)
    return found


def _block(text, root, numbers=None):
    """(start, end) of the block of XML the comparison reads: for an episode, the one with its numbers."""
    if root in {"artist", "album"}:
        found = re.search(rf"<{root}(?:\s[^>]*)?>[\s\S]*</{root}>", text, re.I)
        return found.span() if found else None
    spans = [match.span() for match in re.finditer(rf"<{root}(?:\s[^>]*)?>[\s\S]*?</{root}>", text, re.I)]
    if numbers:
        for span in spans:
            body = text[span[0]:span[1]]
            found = [re.search(rf"<{tag}>\s*(\d+)\s*</{tag}>", body, re.I) for tag in ("season", "episode")]
            if all(found) and tuple(int(item.group(1)) for item in found) == tuple(numbers):
                return span
    return spans[0] if spans else None


def cut(text, root, wanted, numbers=None):
    """The text without the tags that wanted(path, attributes, inner text) picks. A string it returns replaces them."""
    span = _block(text, root, numbers)
    if not span:
        raise AppError("The .nfo could not be read", 400)
    block = text[span[0]:span[1]].encode("utf-8")
    try:
        elements = _elements(block)
    except (expat.ExpatError, ValueError) as exc:
        raise AppError("The .nfo could not be read", 400) from exc
    edits = []
    for path, attributes, start, end in elements:
        inner = re.sub(rb"^<[^>]*>|</[^>]*>$", b"", block[start:end]).decode("utf-8")
        answer = wanted(path, attributes, inner)
        if answer is True:
            while start and block[start - 1:start] in (b" ", b"\t"):
                start -= 1
            if block[start - 1:start] == b"\n":
                start -= 2 if block[start - 2:start - 1] == b"\r" else 1
            edits.append((start, end, b""))
        elif isinstance(answer, str) and answer != inner:
            opened = block[start:end].index(b">") + 1
            closed = block[start:end].rindex(b"</")
            edits.append((start + opened, start + closed, answer.encode("utf-8")))
    for start, end, fresh in sorted(edits, reverse=True):
        block = block[:start] + fresh + block[end:]
    return text[:span[0]] + block.decode("utf-8") + text[span[1]:]


def _by_tags(tags):
    return lambda path, _attributes, _inner: path in tags


def _by_id(kind, legacy):
    """Every place an .nfo can hold this id: uniqueid, imdbid, id, a guid and the list in episodeguide."""
    import html
    import json

    aliases = {kind, "themoviedb"} if kind == "tmdb" else {kind}

    def wanted(path, attributes, inner):
        value = html.unescape(inner).strip()
        if path == "uniqueid":
            return str(attributes.get("type") or "unknown").strip().lower() in aliases
        if path == f"{kind}id":
            return True
        if path == "id":
            return value.startswith("tt") if kind == "imdb" else legacy == kind and not value.startswith("tt")
        if path == "guid":
            return value.lower().startswith(f"{kind}://")
        if path == "episodeguide" and value.startswith("{"):
            try:
                payload = json.loads(value)
            except ValueError:
                return False
            left = {key: item for key, item in payload.items() if str(key).strip().lower() not in aliases}
            if len(left) == len(payload):
                return False
            return html.escape(json.dumps(left, separators=(",", ":")), quote=False) if left else True
        return False

    return wanted


def _read(path):
    with open(path, "rb") as handle:
        raw = handle.read()
    for encoding in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"


def _edit_file(path, root, wanted, backup, save, numbers=None):
    """Cut tags from one file. True when the file changed."""
    text, encoding = _read(path)
    fresh = cut(text, root, wanted, numbers)
    if fresh == text:
        return False
    if backup:
        shutil.copy2(path, f"{path}.bak")
    save(path, fresh.encode(encoding))
    return True


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _edit_video(kind, row, wanted, required=True):
    from curator.video import config, folders, writes

    path = str(row.get("nfo_path") or "")
    real = os.path.realpath(path) if path else ""
    if not real.lower().endswith(".nfo") or not os.path.isfile(real) or not folders.servable(real):
        if required:
            raise AppError("No .nfo file for this item", 404)
        return
    writes.check(real)
    before = _mtime(real)
    numbers = (row.get("season_number"), row.get("episode_number")) if kind == "episode" else None
    if not _edit_file(real, _ROOTS[kind], wanted, config.current().get("nfo_backup"), writes.atomic_write, numbers):
        return
    # A file that was up to date stays so. One that changed since the last scan keeps its old time, so it is still read.
    known = row.get("nfo_mtime")
    if known is not None and before is not None and abs(float(known) - before) < 2:
        from curator.video import store

        store.save_nfo_state(store.table_for(kind) if kind != "season" else "tv_seasons", row["id"], path, _mtime(real))


def _locked(row):
    if row.get("locked"):
        raise AppError("This item is locked. Unlock it to remove a field.", 409)


def remove_video(kind, row, field):
    """Empty one field of a movie, show, season, episode or set, in its .nfo and then in the library. The field gets a
    lock in the library, so a lookup does not bring it back."""
    if not removable(kind, field, ""):
        raise AppError("That field cannot be removed", 400)
    _locked(row)
    if field in _VIDEO_IDS:
        legacy = {"movie": "tmdb", "show": "tvdb"}.get(kind)
        _edit_video(kind, row, _by_id(_VIDEO_IDS[field], legacy))
        return _clear_id(kind, row, field)
    if kind == "season":
        return _remove_season(row, field)
    _edit_video(kind, row, _by_tags(_VIDEO_TAGS[field]))
    _clear_video(kind, row, field)


def _remove_season(row, field):
    # The plot of a season is in season.nfo and, as seasonplot, in tvshow.nfo.
    _edit_video("season", row, _by_tags(_VIDEO_TAGS[field]), required=field != "plot")
    if field == "plot":
        number = str(row.get("season_number"))
        show = db.fetchone("SELECT * FROM tv_shows WHERE id = %s", (row["show_id"],))
        if show:
            _edit_video("show", dict(show), lambda path, attributes, _inner: path == "seasonplot"
                        and str(attributes.get("number") or "").strip() == number, required=False)
    db.execute(
        f"UPDATE tv_seasons SET {field} = NULL, updated_at = NOW(), "
        "locked_fields = (SELECT ARRAY(SELECT DISTINCT unnest(locked_fields || %s::text[]))) WHERE id = %s",
        ([field], row["id"]),
    )


def _clear_id(kind, row, field):
    from curator.video import store

    db.execute(
        f"UPDATE {store.table_for(kind)} SET {field} = NULL, ids = COALESCE(ids, '{{}}'::jsonb) - %s::text, updated_at = NOW(), "
        "locked_fields = (SELECT ARRAY(SELECT DISTINCT unnest(locked_fields || %s::text[]))) WHERE id = %s",
        (_VIDEO_IDS[field], [field, "ids"], row["id"]),
    )


def _clear_video(kind, row, field):
    from curator.video import store

    allowed = store.FIELDS[store.table_for(kind)]
    if field in _LISTS:
        values = {field: []}
    elif field == "certifications":
        values = {field: {}}
    elif field == "playcount":
        values = {field: 0}
    elif field in {"resume_position", "resume_total"}:
        values = {"resume_position": None, "resume_total": None}
    elif field == "rating":
        values = {"rating": None, "votes": None, "ratings": {}}
        values.update({column: None for _key, column in store.RATING_COLUMNS})
    else:
        values = {field: None}
    if field == "votes" and isinstance(row.get("ratings"), dict):
        # Without a lock: the ratings themselves go on being looked up.
        ratings = {key: {**item, "votes": None} if isinstance(item, dict) else item for key, item in row["ratings"].items()}
        db.execute(f"UPDATE {store.table_for(kind)} SET ratings = %s WHERE id = %s", (store._value("ratings", ratings), row["id"]))
    values = {column: value for column, value in values.items() if column in allowed}
    if values:          # a set has no original title in the library
        store.edit(kind, row["id"], values)


def _edit_music(kind, directory, tags, required, wanted=None):
    from resonance.paths import assert_library_writable, assert_readable, atomic_write
    from resonance.settings import load

    folder = directory
    path = next((os.path.join(folder, name) for name in (f"{kind}.nfo", "folder.nfo")
                 if folder and os.path.isfile(os.path.join(folder, name))), "")
    if not path:
        if required:
            raise AppError("No .nfo file for this item", 404)
        return
    assert_readable(path)
    assert_library_writable(folder)
    _edit_file(path, kind, wanted or _by_tags(tags), load().get("nfo_backup"),
               lambda target, data: atomic_write(target, data, binary=True))


def cut_text(kind, directory, tags, text):
    """Take these tags out of an album.nfo or artist.nfo when they hold exactly this text. Used to undo a wrong lookup."""
    import html

    def flat(value):
        return " ".join(html.unescape(str(value or "")).split())

    _edit_music(kind, directory, tags, False,
                lambda path, _attributes, inner: path in tags and flat(inner) == " ".join(str(text or "").split()))


def remove_music(kind, item_id, field, from_kind="", from_id=""):
    """The same for an album or an artist. An artist's biography and genres can be compared in an album.nfo: then they
    go from that file, from artist.nfo and from the artist."""
    from resonance import library

    table, fields = {"artist": ("artists", _ARTIST), "album": ("albums", _ALBUM)}[kind]
    if field not in fields:
        raise AppError("That field cannot be removed", 400)
    columns, tags = fields[field]
    row = db.fetchone(f"SELECT * FROM {table} WHERE id = %s", (item_id,))
    if not row:
        raise AppError("That item is not in the library any more", 404)
    _locked(row)
    if not removable(kind, field, row.get(field)):
        raise AppError("The library uses this id. Change it with Fix Match instead.", 400)
    other = from_id if kind == "artist" and from_kind == "album" else ""
    if other:
        album = db.fetchone("SELECT path, locked FROM albums WHERE id = %s", (other,))
        if not album:
            raise AppError("Album not found", 404)
        _locked(album)
        _edit_music("album", album["path"], _ARTIST_IN_ALBUM.get(field, ()), True)
    _edit_music(kind, row.get("path"), tags, not other)
    if columns:
        sets = [f"{column} = " + ("ARRAY[]::text[]" if column in _LISTS else "NULL") for column in columns]
        if kind == "artist" and field == "biography":
            sets.append("biography_custom = TRUE")
        if kind == "artist" and field == "genres":
            sets += ["genres_custom = TRUE", "genres_from_tags = FALSE"]
        db.execute(
            f"UPDATE {table} SET {', '.join(sets)}, updated_at = NOW(), locked_fields = (SELECT ARRAY(SELECT DISTINCT "
            "unnest(COALESCE(locked_fields, ARRAY[]::text[]) || %s::text[]))) WHERE id = %s",
            (db.text_array([field]), item_id),
        )
    # Reading the files again brings the NFO changes pills up to date.
    for reader, target in ((library.read_artist_nfo if kind == "artist" else library.read_album_nfo, item_id),
                           (library.read_album_nfo, other)):
        if not target:
            continue
        try:
            reader(target)
        except AppError as exc:
            if getattr(exc, "status", None) != 404:
                raise
    return {"ok": True}
