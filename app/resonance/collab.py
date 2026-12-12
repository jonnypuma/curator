"""Collaboration folders: an artist folder such as "Beth Orton & The Chemical Brothers".

MusicBrainz has no artist for most pairings. It has each artist, and the release credits them all. A matched album
carries those ids in its tags (MUSICBRAINZ_ALBUMARTISTID, one per credited artist, with the names in ALBUMARTISTS).
An artist folder with no MusicBrainz id of its own, whose matched albums all credit the same two or more artists, is
a collaboration of those artists. The members are stored on the artist row. Tags and folders are never changed.
"""
from __future__ import annotations

import json
import logging
import os
import re

from resonance import db
from resonance.fields import ARTIST_SEPARATOR, mbid_list

logger = logging.getLogger(__name__)

# What describes one person or band. A collaboration takes its biography, genres and artwork from a member, but
# these stay empty: they would say the pairing was born, formed or named like one of its members.
IDENTITY_FIELDS = frozenset({
    "musicbrainz_artist_id", "sortname", "type", "gender", "formed", "origin", "years_active", "disambiguation",
    "died", "disbanded", "website", "discogs_url", "wikipedia_url", "instruments",
})


def members(artist):
    """The stored members of an artist row: a list of {"id", "name"}. Empty for an artist with its own id."""
    if not artist or artist.get("musicbrainz_artist_id"):
        return []
    value = artist.get("members") or []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = []
    return [item for item in value if isinstance(item, dict) and item.get("id")]


def lead(artist):
    """The member whose artwork the collaboration uses: the one chosen, else the first credited."""
    found = members(artist)
    if not found:
        return None
    chosen = str(artist.get("art_member") or "")
    for item in found:
        if str(item["id"]) == chosen:
            return item
    return found[0]


def lead_id(artist):
    item = lead(artist)
    return str(item["id"]) if item else None


def agreed_members(albums):
    """The members a folder's albums agree on.

    albums maps an album to the (ids, names) pairs of its tracks. An album whose tracks carry no album-artist ids
    says nothing (it is not matched yet). Every album that does must name the same artists, two or more of them.
    The order and the names come from the first album."""
    chosen = None
    for pairs in albums.values():
        credits = {tuple(ids) for ids, _names in pairs if ids}
        if not credits:
            continue
        if len(credits) != 1:
            return []
        ids = next(iter(credits))
        if chosen is None:
            names = next((names for found, names in pairs if tuple(found) == ids and len(names) == len(ids)), [])
            chosen = (ids, names)
        elif set(ids) != set(chosen[0]):
            return []
    if not chosen or len(chosen[0]) < 2:
        return []
    ids, names = chosen
    return [{"id": str(item), "name": names[index] if index < len(names) else ""} for index, item in enumerate(ids)]


def _split_names(value):
    return [part.strip() for part in str(value or "").split(ARTIST_SEPARATOR.strip()) if part.strip()]


def realign(ids, names, library):
    """names in the order of ids.

    Tags do not promise that the names and the ids are in the same order: a file can say "Isobel Campbell; Bill
    Wells" beside the ids of Bill Wells and then Isobel Campbell. Where the library knows an id under one of the
    names in the list, that name belongs to that id, and the other names go to the other ids in the order given."""
    from resonance.fields import norm_name

    keys = [norm_name(name) for name in names]
    placed, used = {}, set()
    for index, item in enumerate(ids):
        want = norm_name((library or {}).get(str(item)) or "")
        if want and want in keys:
            spot = keys.index(want)
            if spot not in used:
                placed[index] = spot
                used.add(spot)
    rest = [spot for spot in range(len(names)) if spot not in used]
    return [names[placed[index]] if index in placed else names[rest.pop(0)] for index in range(len(ids))]


def note_names(known, ids, names, library=None):
    """Remember who each id is, from a list of names that lines up with a list of ids."""
    if ids and len(ids) == len(names):
        for item, name in zip(ids, realign(ids, names, library)):
            known.setdefault(str(item), name)


def library_names():
    """MusicBrainz artist id -> the name the library has for it."""
    rows = db.fetchall("SELECT musicbrainz_artist_id::text AS mbid, name FROM artists WHERE musicbrainz_artist_id IS NOT NULL")
    return {row["mbid"]: row["name"] for row in rows}


def with_names(found, known):
    """found, with each member that has no name given the one the tags told us."""
    known = known or {}
    return [{"id": item["id"], "name": item.get("name") or known.get(str(item["id"]), "")} for item in found]


def _nameless(found):
    return {str(item["id"]) for wanted in found.values() for item in wanted if not item.get("name")}


def _name_from_library(found):
    """A member that is an artist in the library is called what the library calls it."""
    missing = _nameless(found)
    if not missing:
        return
    rows = db.fetchall("SELECT musicbrainz_artist_id::text AS mbid, name FROM artists WHERE musicbrainz_artist_id = ANY(%s::uuid[])",
                       (sorted(missing),))
    names = {row["mbid"]: row["name"] for row in rows}
    for artist, wanted in found.items():
        found[artist] = with_names(wanted, names)


MUSICBRAINZ_NAMES_PER_RUN = 40
_asked = {}          # id -> name, for what MusicBrainz was already asked while Curator runs


def _name_from_musicbrainz(found, stored):
    """A member nothing here can name is looked up at MusicBrainz by its id, once: the name is then stored. A lookup
    that fails leaves the name empty for the next run. The requests go through the usual MusicBrainz pacing."""
    already = set()
    for current in stored.values():
        if isinstance(current, str):
            try:
                current = json.loads(current or "[]")
            except ValueError:
                current = []
        already |= {str(item.get("id")) for item in current or [] if isinstance(item, dict) and item.get("name")}
    names = {mbid: name for mbid, name in _asked.items() if name}
    missing = sorted(_nameless(found) - already - set(names))[:MUSICBRAINZ_NAMES_PER_RUN]
    if not missing and not names:
        return
    try:
        from resonance.sources import musicbrainz

        for mbid in missing:
            try:
                names[mbid] = _asked[mbid] = str((musicbrainz.get_artist(mbid) or {}).get("name") or "")
            except Exception:
                logger.info("no MusicBrainz name for collaboration member %s", mbid, exc_info=True)
    except Exception:
        logger.info("MusicBrainz names for collaboration members", exc_info=True)
    for artist, wanted in found.items():
        found[artist] = with_names(wanted, names)


def _same_name(left, right):
    from resonance.fields import norm_name

    return norm_name(left) == norm_name(right)


def wrong_own_id(artist_name, own_id, found):
    """True when the folder's own id is really the id of one of its members.

    An older version gave a collaboration folder the id of the first credited artist, or of a near match for the
    joint name. The folder is that artist only when it carries that artist's name."""
    for item in found or []:
        if str(item["id"]) == str(own_id or ""):
            return bool(item.get("name")) and not _same_name(item["name"], artist_name)
    return False


def _as_list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except ValueError:
            value = []
    return value or []


def _names_the_credit(name, credit):
    """"Bright Eyes & Her Space Holiday" names the two artists of "Bright Eyes vs. Her Space Holiday"."""
    from resonance.fields import norm_name

    def key(text):
        return norm_name(re.sub(r"(?i)(?<![a-z])(?:and|vs|versus|x|with)(?![a-z])", " ", str(text or "")))

    names = [key(item.get("name")) for item in credit]
    return all(names) and key(name) in {"".join(names), "".join(names[::-1])}


def is_the_pairing(name, path, albums):
    """True when an artist entry is the collaboration its albums credit: Curator made it for that credit, or it and its
    folder both carry the names of the credited artists. albums are rows with credit and credit_text."""
    from resonance.fields import norm_name

    folder = os.path.basename(str(path or "").rstrip("/\\"))
    for album in albums or []:
        credit = [item for item in _as_list(album.get("credit")) if isinstance(item, dict) and item.get("id")]
        if len(credit) < 2 or not is_pairing(album.get("credit_text"), credit):
            continue
        if is_own_path(path):
            return True
        if norm_name(name) == norm_name(folder) and (
                norm_name(name) == norm_name(album["credit_text"]) or _names_the_credit(name, credit)):
            return True
    return False


def take_off_member_ids(artist_ids=None):
    """A collaboration that carries the id of one of its artists loses it. Returns how many.

    Applying a match used to store the first credited artist's id on the entry. It then passed for that artist: it had
    the Duplicate pill, that artist's dates and links, and no members. A real artist's folder that only holds albums
    made with others keeps its id, and so does a pairing that has an id of its own."""
    scope = "" if artist_ids is None else "AND ar.id = ANY(%s::uuid[])"
    params = () if artist_ids is None else ([str(item) for item in artist_ids],)
    rows = db.fetchall(
        "SELECT ar.id::text AS id, ar.name, ar.path, ar.musicbrainz_artist_id::text AS own, ar.locked_fields FROM artists ar "
        f"WHERE ar.musicbrainz_artist_id IS NOT NULL AND NOT COALESCE(ar.locked, FALSE) {scope}", params)
    if not rows:
        return 0
    crediting = {}
    for album in db.fetchall("SELECT artist_id::text AS artist_id, credit, credit_text FROM albums WHERE credit <> '[]'::jsonb"):
        for item in _as_list(album.get("credit")):
            if isinstance(item, dict):
                crediting.setdefault(str(item.get("id")), []).append(album)
    taken = {}
    for row in rows:
        # An entry Curator made is judged by its own albums. A folder's album can be listed under another entry.
        albums = [album for album in crediting.get(row["own"], []) if not is_own_path(row["path"]) or album["artist_id"] == row["id"]]
        if is_the_pairing(row["name"], row["path"], albums):
            taken[row["id"]] = (row["name"], set(row.get("locked_fields") or []))
    done = 0
    for artist_id, (name, kept) in taken.items():
        if "musicbrainz_artist_id" in kept:
            continue
        blank = sorted(IDENTITY_FIELDS - {"type"} - kept)
        db.execute(f"UPDATE artists SET {', '.join(f'{field} = NULL' for field in blank)}, discography = '[]'::jsonb, "
                   "discography_fetched_at = NULL, updated_at = NOW() WHERE id = %s", (artist_id,))
        logger.info("%s is a collaboration and no longer has the MusicBrainz id of one of its artists", name)
        done += 1
    return done


def _foreign_own_id(artist_name, own_id, found):
    """True when the folder's own id is not one of its members and MusicBrainz knows that id under another name.

    An old search for "Biosphere / Deathprod" could settle on some other artist called Biosphere. A real entry for
    the pairing carries the pairing's name. Asked once per id; when MusicBrainz does not answer the id stays."""
    own = str(own_id or "")
    if not own or own in {str(item["id"]) for item in found or []}:
        return False
    if own not in _asked:
        try:
            from resonance.sources import musicbrainz

            _asked[own] = str((musicbrainz.get_artist(own) or {}).get("name") or "")
        except Exception:
            logger.info("no MusicBrainz name for %s", own, exc_info=True)
            return False
    return bool(_asked[own]) and not _same_name(_asked[own], artist_name)


_ONE_ID = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def _ids_restored(done=False):
    """Whether the one-time repair of restore_ids has run. It puts back ids that 4.7.1 to 4.7.4 took off. Run on
    every pass, it would also give back an id the user cleared on purpose, or give a pairing's folder the id of one
    member when its albums are tagged with that one only."""
    from resonance.paths import config_dir

    marker = os.path.join(config_dir(), "collab-ids-restored")
    if done:
        try:
            with open(marker, "w", encoding="utf-8") as handle:
                handle.write("done")
        except OSError:
            logger.info("could not write %s", marker, exc_info=True)
        return True
    return os.path.exists(marker)


def restore_ids():
    """Give an artist folder that has no MusicBrainz id the id its own albums carry. Returns how many.

    Every album of the folder that credits one artist must name the same artist: that artist is the folder. This
    is what puts back the ids that versions 4.7.1 to 4.7.4 took off real artists (Death Cab for Cutie, The Supremes)
    because their folder also held albums made with others. An id another, differently named artist already has is
    left alone, and so is a locked artist."""
    root = own_root() + os.sep
    rows = db.fetchall(
        """
        SELECT ar.id::text AS id, ar.name, lower(min(btrim(t.tags->>'musicbrainz_albumartistid'))) AS mbid
        FROM artists ar JOIN albums al ON al.artist_id = ar.id JOIN tracks t ON t.album_id = al.id
        WHERE ar.musicbrainz_artist_id IS NULL AND NOT COALESCE(ar.locked, FALSE) AND left(ar.path, %s) <> %s
          AND btrim(COALESCE(t.tags->>'musicbrainz_albumartistid', '')) ~ %s
        GROUP BY ar.id, ar.name
        HAVING count(DISTINCT lower(btrim(t.tags->>'musicbrainz_albumartistid'))) = 1
        """,
        (len(root), root, _ONE_ID),
    )
    restored = 0
    for row in rows:
        if db.artist_mbid_blocked(row["mbid"], row["name"], row["id"]):
            continue
        db.execute("UPDATE artists SET musicbrainz_artist_id = %s, members = '[]'::jsonb, updated_at = NOW() "
                   "WHERE id = %s AND musicbrainz_artist_id IS NULL", (row["mbid"], row["id"]))
        restored += 1
    if restored:
        logger.info("%s artist folders have the MusicBrainz id of their own albums again", restored)
    return restored


def refresh_albums(artist_ids=None):
    """Store on each album the artists its tags credit, when they credit two or more. Returns how many changed.

    This is what makes a collaboration album known wherever it sits: in a folder of its own, or (the way Lidarr files
    it) inside the folder of the first credited artist."""
    scope = "" if artist_ids is None else "AND al.artist_id = ANY(%s::uuid[])"
    params = () if artist_ids is None else ([str(item) for item in artist_ids],)
    rows = db.fetchall(
        f"""
        SELECT DISTINCT al.id::text AS album_id, t.tags->>'musicbrainz_albumartistid' AS ids, t.tags->>'albumartists' AS names,
               t.tags->>'musicbrainz_artistid' AS track_ids, t.tags->>'artists' AS track_names, t.tags->>'albumartist' AS credit
        FROM albums al JOIN tracks t ON t.album_id = al.id
        WHERE position(';' in COALESCE(t.tags->>'musicbrainz_albumartistid', '')) > 0 {scope}
        """,
        params,
    )
    pairs, named, texts = {}, {}, {}
    library = library_names() if rows else {}
    for row in rows:
        ids = mbid_list(row.get("ids"))
        pairs.setdefault(row["album_id"], []).append((ids, []))
        note_names(named.setdefault(row["album_id"], {}), ids, _split_names(row.get("names")), library)
        note_names(named[row["album_id"]], mbid_list(row.get("track_ids")), _split_names(row.get("track_names")), library)
        text = str(row.get("credit") or "").strip()
        if text:
            texts.setdefault(row["album_id"], text)
    found = {album: with_names(agreed_members({album: found_pairs}), named.get(album)) for album, found_pairs in pairs.items()}
    _name_from_library(found)
    stored = db.fetchall(
        f"SELECT al.id::text AS id, al.credit, al.credit_text FROM albums al "
        f"WHERE (al.credit <> '[]'::jsonb OR al.id = ANY(%s::uuid[])) {scope}",
        ([album for album, wanted in found.items() if wanted],) + params)
    if artist_ids is None:
        _name_from_musicbrainz(found, {row["id"]: row.get("credit") for row in stored})
    changed = 0
    for row in stored:
        current = _as_list(row.get("credit"))
        target = _fill_names(found.get(row["id"], []), current)
        text = texts.get(row["id"], "") if target else ""
        if target == current and text == (row.get("credit_text") or ""):
            continue
        db.execute("UPDATE albums SET credit = %s::jsonb, credit_text = %s WHERE id = %s", (json.dumps(target), text, row["id"]))
        changed += 1
    _fill_album_artists(artist_ids)
    return changed


def _fill_album_artists(artist_ids=None):
    """Fill a blank Album artists on the tracks of a collaboration album: every credited artist apart, "Biosphere; Sketch".

    Picard does not write that tag unless a script tells it to. This is the library only; the file gets it the next
    time the track is saved. A file that is read again is filled again at the end of the scan."""
    scope = "" if artist_ids is None else "AND al.artist_id = ANY(%s::uuid[])"
    params = () if artist_ids is None else ([str(item) for item in artist_ids],)
    db.execute(
        f"""
        UPDATE tracks t
        SET tags = t.tags || jsonb_build_object('albumartists', c.names)
        FROM (
            SELECT al.id, string_agg(btrim(e.item->>'name'), '; ' ORDER BY e.n) AS names
            FROM albums al CROSS JOIN LATERAL jsonb_array_elements(al.credit) WITH ORDINALITY AS e(item, n)
            WHERE al.credit <> '[]'::jsonb AND NOT COALESCE(al.locked, FALSE) {scope}
            GROUP BY al.id
            HAVING bool_and(COALESCE(btrim(e.item->>'name'), '') <> '')
        ) c
        WHERE t.album_id = c.id
          AND COALESCE(btrim(t.tags->>'albumartists'), '') = ''
          AND position(';' in COALESCE(t.tags->>'musicbrainz_albumartistid', '')) > 0
        """,
        params,
    )


_own_root = {}
_last_refresh = {"at": 0.0}


def own_root():
    """Where a collaboration that has no folder in the library keeps its row: a folder Curator owns, outside the
    music folders, so no scan ever takes it for music or removes it.

    Worked out once per DATA_DIR: it is asked for every row of every pass, and resolving the folder on disk each
    time made a pass over a large library take seconds."""
    key = os.environ.get("DATA_DIR", "/data")
    if key not in _own_root:
        from resonance.paths import data_dir

        _own_root[key] = os.path.join(data_dir(), "collaborations")
    return _own_root[key]


def refreshed_since(moment):
    """True when a whole-library refresh finished after this time (time.time())."""
    return _last_refresh["at"] >= float(moment or 0)


def is_own_path(path):
    import os

    return os.path.normpath(str(path or "")).startswith(os.path.normpath(own_root()) + os.sep)


def release_credit_ids(tracks):
    """The album-artist ids every tagged file of a release agrees on, when there are two or more. Else ()."""
    found = set()
    for track in tracks or []:
        raw = track.get("tags") if isinstance(track.get("tags"), dict) else None
        if raw is None and isinstance(track.get("raw"), dict):
            raw = track["raw"]
        ids = tuple(mbid_list((raw or {}).get("musicbrainz_albumartistid")))
        if ids:
            found.add(ids)
    if len(found) != 1:
        return ()
    ids = next(iter(found))
    return ids if len(ids) >= 2 else ()


def _homes(conn=None):
    """Set of member ids -> the artist that is that collaboration. A real folder wins over one Curator made."""
    sql = ("SELECT id::text AS id, path, members FROM artists "
           "WHERE musicbrainz_artist_id IS NULL AND members <> '[]'::jsonb ORDER BY created_at")
    rows = conn.execute(sql).fetchall() if conn is not None else db.fetchall(sql)
    homes = {}
    for row in rows:
        key = frozenset(str(item.get("id")) for item in _as_list(row.get("members")) if isinstance(item, dict))
        if len(key) < 2:
            continue
        if key not in homes or (is_own_path(homes[key][1]) and not is_own_path(row["path"])):
            homes[key] = (row["id"], row["path"])
    return {key: value[0] for key, value in homes.items()}


def _named_folders(conn=None):
    """Artist name (normalised) -> the artist with that name that has a folder in the library.

    MusicBrainz lists some pairings as one artist ("Waylon Jennings & Willie Nelson" has an id of its own) and still
    credits other releases of theirs to the two artists apart. Both kinds belong under the one folder that carries
    the pairing's name, whether that folder has an id or not."""
    from resonance.fields import norm_name

    sql = "SELECT id::text AS id, name, path FROM artists ORDER BY created_at"
    rows = conn.execute(sql).fetchall() if conn is not None else db.fetchall(sql)
    found = {}
    for row in rows:
        key = norm_name(row.get("name"))
        if key and not is_own_path(row.get("path")):
            found.setdefault(key, row["id"])
    return found


def release_credit_text(tracks):
    """The album artist as the files of a release print it."""
    for track in tracks or []:
        raw = track.get("tags") if isinstance(track.get("tags"), dict) else None
        if raw is None and isinstance(track.get("raw"), dict):
            raw = track["raw"]
        text = str((raw or {}).get("albumartist") or "").strip()
        if text:
            return text
    return ""


_homes_cache = {"at": 0.0, "named": {}, "homes": {}}
HOMES_KEPT = 60


def _cached_homes(conn):
    import time

    now = time.time()
    if now - _homes_cache["at"] > HOMES_KEPT:
        _homes_cache.update({"at": now, "named": _named_folders(conn), "homes": _homes(conn)})
    return _homes_cache["named"], _homes_cache["homes"]


def forget_homes():
    _homes_cache["at"] = 0.0


def home_for(conn, ids, text=""):
    """The artist a release with these album-artist ids is listed under, when that collaboration exists already:
    the folder that carries the printed credit as its name, else the entry with the same members. None when the
    setting is off or the credit is a guest credit ("A feat. B"): the album then stays with the artist of its folder."""
    if len(ids or ()) < 2 or not enabled() or not is_pairing(text, []):
        return None
    from resonance.fields import norm_name

    named, homes = _cached_homes(conn)
    return named.get(norm_name(text)) or homes.get(frozenset(str(item) for item in ids))


# A guest word, wherever it stands alone: followed by anything that is not a letter, so "feat. X", "feat X" and the
# "feat․ X" some tags use (a one dot leader, not a full stop) are all caught.
_NOT_EQUALS = re.compile(r"(?<![A-Za-z])(?:feat|featuring|ft|with|w/|presents?|pres|introducing)(?![A-Za-z])", re.IGNORECASE)


def is_pairing(text, credit):
    """True when the printed credit names its artists as equals: "Bill Wells & Aidan Moffat", "A / B", "A vs. B".

    "A feat. B", "A with B" and "A presents B" are A's own releases with a guest. A credit printed as just one of the artists
    ("Madonna", with a second id in the tags) is that artist's release. Neither is a collaboration to list apart."""
    from resonance.fields import norm_name

    text = str(text or "").strip()
    if not text or _NOT_EQUALS.search(text) or "various artists" in text.casefold():
        return False
    key = norm_name(text)
    return bool(key) and not any(norm_name(item.get("name")) == key for item in credit or [])


def enabled():
    """Settings, Music: list collaboration albums under an artist of their own. Off leaves every album with the
    artist of its folder; the other artists' pages still link to it under With others."""
    try:
        from resonance.settings import load

        return load().get("collab_artists", True) is not False
    except Exception:
        return True


def _real_folders():
    """Folder (and remembered folder) -> the artist of that folder, for every artist with a folder in the library."""
    found = {}
    for row in db.fetchall("SELECT id::text AS id, path, folder_aliases FROM artists"):
        if is_own_path(row["path"]):
            continue
        for path in [row["path"], *(row.get("folder_aliases") or [])]:
            if path:
                found.setdefault(os.path.normpath(str(path)), row["id"])
    return found


def folder_artist(album_path, folders):
    """The artist whose folder this album folder is in."""
    path = os.path.normpath(str(album_path or ""))
    while True:
        parent = os.path.dirname(path)
        if not parent or parent == path:
            return None
        if parent in folders:
            return folders[parent]
        path = parent


def assign_albums():
    """List an album whose credit names several artists as equals under the artist that is that collaboration.

    This is the tags deciding, not the folder: "Bill Wells & Aidan Moffat" albums filed in the Bill Wells folder are
    listed under Bill Wells & Aidan Moffat. The files stay where they are. A pairing with no folder of its own in
    the library gets an artist entry kept in Curator's data folder. An album under such an entry that should not be
    there (a guest credit, the setting switched off, tags that changed) goes back to the artist of its folder.
    Returns how many albums or artists changed."""
    import hashlib

    root = own_root() + os.sep
    albums = db.fetchall(
        "SELECT al.id::text AS id, al.artist_id::text AS artist_id, al.path, al.credit, al.credit_text, ar.path AS artist_path "
        "FROM albums al JOIN artists ar ON ar.id = al.artist_id "
        "WHERE al.credit <> '[]'::jsonb OR left(ar.path, %s) = %s ORDER BY al.created_at", (len(root), root))
    from resonance.fields import norm_name

    homes = _homes()
    named = _named_folders()
    on = enabled()
    folders = None
    changed = 0
    for album in albums:
        credit = [item for item in _as_list(album.get("credit")) if isinstance(item, dict) and item.get("id")]
        key = frozenset(str(item["id"]) for item in credit)
        if not (on and len(key) >= 2 and is_pairing(album.get("credit_text"), credit)):
            if is_own_path(album.get("artist_path")):
                if folders is None:
                    folders = _real_folders()
                back = folder_artist(album.get("path"), folders)
                if back and back != album["artist_id"]:
                    db.execute("UPDATE albums SET artist_id = %s, updated_at = NOW() WHERE id = %s", (back, album["id"]))
                    changed += 1
            continue
        # A folder that carries the credit as its name comes first, whatever id it has: no second entry beside it.
        home = named.get(norm_name(album.get("credit_text"))) or homes.get(key)
        if not home:
            name = (album.get("credit_text") or " & ".join(item.get("name") or "" for item in credit)).strip() or "Collaboration"
            path = os.path.join(own_root(), hashlib.sha1("|".join(sorted(key)).encode()).hexdigest()[:16])
            try:
                os.makedirs(path, exist_ok=True)
            except OSError:
                logger.info("could not make %s", path, exc_info=True)
            row = db.fetchone(
                "INSERT INTO artists (name, path, members) VALUES (%s, %s, %s::jsonb) "
                "ON CONFLICT (path) DO UPDATE SET members = EXCLUDED.members, updated_at = NOW() RETURNING id::text AS id",
                (name[:255], path, json.dumps(credit)))
            home = homes[key] = row["id"]
            changed += 1
        if album["artist_id"] != home:
            db.execute("UPDATE albums SET artist_id = %s, updated_at = NOW() WHERE id = %s", (home, album["id"]))
            changed += 1
    # An entry Curator made is called what its albums print. It was named after the first album it was made for, and
    # that one may have gone back to its artist since ("Boris feat. Uniform" for the albums of Boris & Uniform).
    db.execute(
        """
        UPDATE artists ar SET name = LEFT(picked.name, 255), updated_at = NOW()
        FROM (
            SELECT DISTINCT ON (al.artist_id) al.artist_id, btrim(al.credit_text) AS name
            FROM albums al WHERE btrim(al.credit_text) <> ''
            GROUP BY al.artist_id, btrim(al.credit_text)
            ORDER BY al.artist_id, count(*) DESC, btrim(al.credit_text)
        ) picked
        WHERE picked.artist_id = ar.id AND left(ar.path, %s) = %s AND NOT COALESCE(ar.name_custom, FALSE)
          AND ar.name IS DISTINCT FROM LEFT(picked.name, 255)
        """,
        (len(root), root),
    )
    # An entry Curator made that no album is listed under any more has nothing left to show.
    forget_homes()
    from resonance.library import _scan_is_running

    # Not while a scan runs (it may be filing an album under the entry in a transaction not visible here), and not an
    # entry touched in the last minutes: a DELETE would take the album with it through the foreign key.
    gone = [] if _scan_is_running() else db.fetchall(
        "DELETE FROM artists ar WHERE left(ar.path, %s) = %s AND ar.updated_at < NOW() - interval '10 minutes' "
        "AND NOT EXISTS (SELECT 1 FROM albums al WHERE al.artist_id = ar.id) RETURNING ar.path", (len(root), root))
    for row in gone:
        try:
            if is_own_path(row["path"]) and os.path.isdir(row["path"]) and not os.listdir(row["path"]):
                os.rmdir(row["path"])
        except OSError:
            pass
    return changed + len(gone)


def name_folders_again():
    """An artist folder that carries the printed credit of some collaboration as its name gets its name worked out
    again now, not at its next scan. The Bill Wells folder was called "Bill Wells & Aidan Moffat", which made it
    look like a second copy of that collaboration."""
    root = own_root() + os.sep
    rows = db.fetchall(
        "SELECT ar.path FROM artists ar WHERE NOT COALESCE(ar.name_custom, FALSE) AND left(ar.path, %s) <> %s "
        "AND EXISTS (SELECT 1 FROM albums al WHERE al.credit_text <> '' AND lower(btrim(al.credit_text)) = lower(btrim(ar.name)))",
        (len(root), root))
    if not rows:
        return 0
    from resonance import scanner

    for row in rows:
        scanner._refresh_artist_name(row["path"])
    # Still named after a collaboration: an artist with an id of its own whose folder holds no album of its alone
    # (Jools Holland, with one album made with Ruby Turner). The folder is named after the artist.
    left = db.fetchall(
        "SELECT ar.id::text AS id, ar.path FROM artists ar WHERE NOT COALESCE(ar.name_custom, FALSE) AND left(ar.path, %s) <> %s "
        "AND ar.musicbrainz_artist_id IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM albums al WHERE al.credit_text <> '' AND lower(btrim(al.credit_text)) = lower(btrim(ar.name)))",
        (len(root), root))
    for row in left:
        folder = os.path.basename(str(row["path"]).rstrip("/\\"))
        if folder:
            db.execute("UPDATE artists SET name = %s, updated_at = NOW() WHERE id = %s AND name IS DISTINCT FROM %s",
                       (folder[:255], row["id"], folder[:255]))
    return len(rows)


def refuse_merge(*artists):
    """Merging is for two folders of one artist. An entry Curator made for a collaboration has no folder, and its
    albums follow their tags, so a merge would only rename album folders and be undone at the next start."""
    from resonance.errors import AppError

    for artist in artists:
        if artist and is_own_path(artist.get("path")):
            raise AppError(
                f"{artist.get('name') or 'This artist'} is a collaboration that Curator lists from its albums' tags. It has no "
                "folder of its own, so there is nothing to merge. To stop listing collaborations apart, switch that off "
                "under Settings, Music.", 400)


def lead_library_artist(artist_id):
    """The library artist that is the lead member of this collaboration, for showing its pictures. None otherwise."""
    artist = db.fetchone("SELECT id, musicbrainz_artist_id, members, art_member FROM artists WHERE id = %s", (artist_id,))
    chosen = lead_id(artist)
    if not chosen:
        return None
    row = db.fetchone("SELECT id FROM artists WHERE musicbrainz_artist_id = %s AND id <> %s ORDER BY created_at LIMIT 1",
                      (chosen, artist_id))
    return row["id"] if row else None


def _credits_by_name():
    """Printed credit (normalised) -> its members, for every credit the library's albums agree on.

    An artist entry with no albums of its own, named exactly like the credit of albums that sit in another folder,
    is that collaboration."""
    from resonance.fields import norm_name

    rows = db.fetchall("SELECT DISTINCT credit_text, credit FROM albums WHERE credit <> '[]'::jsonb AND credit_text <> ''")
    seen = {}
    for row in rows:
        key = norm_name(row["credit_text"])
        credit = _as_list(row.get("credit"))
        if key and credit:
            seen.setdefault(key, []).append(credit)
    agreed = {}
    for key, credits in seen.items():
        if len({frozenset(str(item["id"]) for item in credit) for credit in credits}) == 1:
            agreed[key] = max(credits, key=lambda credit: sum(1 for item in credit if item.get("name")))
    return agreed


def refresh(artist_ids=None):
    changed = _refresh(artist_ids)
    if artist_ids is None:
        import time

        _last_refresh["at"] = time.time()
    return changed


def _refresh(artist_ids=None):
    """Work out the credit of every collaboration album and the members of every artist folder (or of those named).
    Returns how many rows changed.

    An entry with an id of its own is not a collaboration. take_off_member_ids first removes an id that is really one of
    its members', except on a locked artist or a locked id."""
    from resonance.fields import norm_name

    changed = refresh_albums(artist_ids)
    changed += take_off_member_ids(artist_ids)
    if artist_ids is None and not _ids_restored():
        try:
            changed += restore_ids()
            _ids_restored(True)
        except Exception:
            logger.exception("putting artist ids back")
    scope = "" if artist_ids is None else "AND ar.id = ANY(%s::uuid[])"
    params = () if artist_ids is None else ([str(item) for item in artist_ids],)
    rows = db.fetchall(
        f"""
        SELECT DISTINCT ar.id::text AS artist_id, al.id::text AS album_id,
               t.tags->>'musicbrainz_albumartistid' AS ids, t.tags->>'albumartists' AS names,
               t.tags->>'musicbrainz_artistid' AS track_ids, t.tags->>'artists' AS track_names,
               t.tags->>'albumartist' AS credit
        FROM artists ar JOIN albums al ON al.artist_id = ar.id JOIN tracks t ON t.album_id = al.id
        WHERE ar.musicbrainz_artist_id IS NULL {scope}
        """,
        params,
    )
    from resonance.fields import norm_name as _norm

    by_artist, named, said = {}, {}, {}
    library = library_names() if rows else {}
    for row in rows:
        ids = mbid_list(row.get("ids"))
        by_artist.setdefault(row["artist_id"], {}).setdefault(row["album_id"], []).append((ids, []))
        if _norm(row.get("credit")):
            said.setdefault(row["artist_id"], {}).setdefault(bool(ids), set()).add(_norm(row.get("credit")))
        # ALBUMARTISTS is often empty. ARTISTS names the same people on the tracks, so any list of names that lines
        # up with its list of ids says who an id is.
        note_names(named.setdefault(row["artist_id"], {}), ids, _split_names(row.get("names")), library)
        note_names(named[row["artist_id"]], mbid_list(row.get("track_ids")), _split_names(row.get("track_names")), library)
    found = {artist: with_names(agreed_members(albums), named.get(artist)) for artist, albums in by_artist.items()}
    for artist, texts in said.items():
        # An album with no ids yet still says who it is by: one credited to somebody else means this folder is not
        # the pairing's own, it is a folder that also holds some of the pairing's albums.
        if found.get(artist) and texts.get(False, set()) - texts.get(True, set()):
            found[artist] = []
    _name_from_library(found)
    stored = db.fetchall(
        f"SELECT ar.id::text AS id, ar.name, ar.members, ar.musicbrainz_artist_id::text AS own, ar.locked, ar.locked_fields "
        f"FROM artists ar WHERE (ar.members <> '[]'::jsonb OR ar.musicbrainz_artist_id IS NULL) {scope}",
        params)
    if artist_ids is None:
        _name_from_musicbrainz(found, {row["id"]: row.get("members") for row in stored})
    by_name = _credits_by_name()
    for row in stored:
        wanted = found.get(row["id"], [])
        own = row.get("own")
        if own:
            # An artist with an id of its own is that artist. Versions 4.7.1 to 4.7.4 took the id off when the folder
            # looked like a pairing's, and that guess was wrong for real artists whose folder also holds albums made
            # with others. An id is never removed here now; restore_ids puts back the ones that were.
            wanted = []
        elif not wanted and row["id"] not in by_artist:
            # No albums in its own folder: the albums with this exact credit sit in another artist's folder.
            wanted = [dict(item) for item in by_name.get(norm_name(row.get("name")), [])]
        current = _as_list(row.get("members"))
        target = _fill_names(wanted, current)
        if target == current and (not own or not wanted):
            continue
        db.execute("UPDATE artists SET members = %s::jsonb, updated_at = NOW() WHERE id = %s", (json.dumps(target), row["id"]))
        changed += 1
    if artist_ids is not None:
        return changed                 # the library-wide steps run at start-up and at the end of each scan
    try:
        name_folders_again()
    except Exception:
        logger.exception("naming artist folders again")
    # An entry without a folder has no artist.nfo. One that an earlier version wrote into Curator's data folder is
    # not a file any player reads, and its mark would show a "changed .nfo" pill for good.
    root = own_root() + os.sep
    db.execute("UPDATE artists SET has_nfo = FALSE, nfo_digest = NULL WHERE left(path, %s) = %s AND (has_nfo OR nfo_digest IS NOT NULL)",
               (len(root), root))
    return changed + assign_albums()


def _fill_names(wanted, current):
    """wanted, with the name already stored for an id kept. Two albums can name one id differently ("X" on one,
    "Beth Orton" on another), and without this the stored name would change from one run to the next."""
    known = {str(item.get("id")): item.get("name") or "" for item in current or [] if isinstance(item, dict)}
    return [{"id": item["id"], "name": known.get(str(item["id"])) or item.get("name") or ""} for item in wanted]


def refresh_quietly(artist_ids=None):
    try:
        return refresh(artist_ids)
    except Exception:
        logger.exception("could not work out the collaboration members")
        return 0


_ALBUM_FIELDS = """
    al.id::text AS album_id, al.title, COALESCE(al.original_year, al.release_year) AS year, al.credit_text,
    ar.id::text AS artist_id, ar.name AS artist_name
"""


def page_facts(artist):
    """For the artist page.

    A collaboration gets its members (with the library artist each one is, when there is one) and "elsewhere": the
    albums with exactly this credit that sit in another artist's folder. An artist with its own id gets
    "with_others": every album that credits it together with others and is not in its own folder."""
    found = members(artist)
    if found:
        own = db.fetchall(
            "SELECT id::text AS id, musicbrainz_artist_id::text AS mbid FROM artists WHERE musicbrainz_artist_id = ANY(%s::uuid[])",
            ([item["id"] for item in found],))
        library = {row["mbid"]: row["id"] for row in own}
        chosen = lead_id(artist)
        elsewhere = db.fetchall(
            f"""
            SELECT {_ALBUM_FIELDS} FROM albums al JOIN artists ar ON ar.id = al.artist_id
            WHERE al.credit @> %s::jsonb AND jsonb_array_length(al.credit) = %s AND al.artist_id <> %s
            ORDER BY COALESCE(al.original_year, al.release_year) NULLS LAST, lower(al.title)
            """,
            (json.dumps([{"id": str(item["id"])} for item in found]), len(found), artist["id"]),
        )
        return {"members": [{"id": item["id"], "name": item.get("name") or "", "artist_id": library.get(str(item["id"])),
                             "lead": str(item["id"]) == chosen} for item in found],
                "with_others": [], "elsewhere": [dict(row) for row in elsewhere],
                "own_folder": not is_own_path(artist.get("path"))}
    mbid = artist.get("musicbrainz_artist_id")
    if not mbid:
        return {"members": [], "with_others": [], "elsewhere": []}
    rows = db.fetchall(
        f"""
        SELECT {_ALBUM_FIELDS} FROM albums al JOIN artists ar ON ar.id = al.artist_id
        WHERE (al.credit @> %s::jsonb OR (ar.musicbrainz_artist_id IS NULL AND ar.members @> %s::jsonb))
          AND al.artist_id <> %s
        ORDER BY COALESCE(al.original_year, al.release_year) NULLS LAST, lower(al.title)
        """,
        (json.dumps([{"id": str(mbid)}]), json.dumps([{"id": str(mbid)}]), artist["id"]),
    )
    return {"members": [], "with_others": [dict(row) for row in rows], "elsewhere": []}


def set_lead(artist_id, member_id):
    """Choose which member's artwork the collaboration uses."""
    from resonance.errors import AppError

    artist = db.fetchone("SELECT id, members, musicbrainz_artist_id FROM artists WHERE id = %s", (artist_id,))
    if not artist:
        raise AppError("Artist not found", 404)
    if str(member_id) not in {str(item["id"]) for item in members(artist)}:
        raise AppError("That artist is not a member of this collaboration", 400)
    db.execute("UPDATE artists SET art_member = %s, updated_at = NOW() WHERE id = %s", (str(member_id), artist_id))
    return page_facts(db.fetchone("SELECT * FROM artists WHERE id = %s", (artist_id,)))
