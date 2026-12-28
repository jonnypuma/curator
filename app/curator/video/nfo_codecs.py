"""Correct the audio codec in the .nfo files versions before 5.3.1 wrote.

They wrote ac3 for Dolby Digital Plus and truehd for Atmos without TrueHD, and Kodi shows the audio logo by that name.
The database had the right name all along, so nothing marks these files as different. This runs one time after the
update. Only the codec names are replaced: the rest of each .nfo stays as it is, whoever wrote it. A locked item is left
alone, as everywhere."""
import json
import logging
import os
import re
import threading

from curator.video import config, nfo_write, work_track
from curator.video import nfo as nfo_read
from resonance import db

logger = logging.getLogger(__name__)

# The name of a track in the database -> what was written for it by mistake.
_WRONG = {"Dolby Digital Plus": {"ac3", "e-ac-3"}, "Atmos": {"truehd"}, "Dolby Digital": {"ac-3"}}
_DETAILS = re.compile(r"<streamdetails>.*?</streamdetails>", re.S | re.I)
_AUDIO = re.compile(r"<audio>.*?</audio>", re.S | re.I)
_CODEC = re.compile(r"(<codec>)\s*([^<]*?)\s*(</codec>)", re.I)


def corrected(text, tracks):
    """The .nfo text with the right codec names, or None when there is nothing to correct.

    The tracks are compared one by one, so a file that lists another number of them is left alone."""
    details = _DETAILS.search(text or "")
    if not details:
        return None
    blocks = _AUDIO.findall(details.group(0))
    if not blocks or len(blocks) != len(tracks or []):
        return None
    names = iter(str(track.get("codec") or "") for track in tracks)

    def fix(block):
        name = next(names)
        return _CODEC.sub(lambda found: found.group(1) + (nfo_write.audio_codec(name) if found.group(2).lower() in _WRONG.get(name, ())
                                                          else found.group(2)) + found.group(3), block.group(0), count=1)

    fixed = _AUDIO.sub(fix, details.group(0))
    return None if fixed == details.group(0) else text[:details.start()] + fixed + text[details.end():]


def _candidates():
    """(table, row) of every movie and episode with an .nfo and a track whose name was written wrong."""
    names = list(_WRONG)
    found = []
    for table, extra in (("movies", ""), ("tv_episodes", " AND NOT t.missing")):
        for row in db.fetchall(
            f"""
            SELECT t.id::text AS id, t.nfo_path, t.locked, f.audio_tracks FROM {table} t JOIN video_files f ON f.id = t.file_id
            WHERE COALESCE(t.nfo_path, '') <> ''{extra}
              AND EXISTS (SELECT 1 FROM jsonb_array_elements(f.audio_tracks) a WHERE a->>'codec' = ANY(%s))
            ORDER BY t.nfo_path
            """,
            (names,),
        ):
            found.append((table, dict(row)))
    return found


def _correct(table, row, backup):
    """True when the file was changed, None when its folder cannot be reached."""
    path = row["nfo_path"]
    if not os.path.isfile(path):
        return False if os.path.isdir(os.path.dirname(path)) else None
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-8")
    fixed = corrected(text, row["audio_tracks"])
    if fixed is None:
        return False
    before = nfo_read.mtime(path)
    written, mtime = nfo_write.write(path, fixed, policy="overwrite", backup=backup)
    if written:
        # Remember the new date only when the old one was known, or the next scan would miss an edit made elsewhere.
        db.execute(f"UPDATE {table} SET nfo_mtime = %s WHERE id = %s AND abs(nfo_mtime - %s) < 1", (mtime, row["id"], before))
    return bool(written)


def run_once():
    """Correct every such file, one time. Returns {"movies": n, "episodes": n}, or None when there was nothing to do."""
    from resonance.paths import atomic_write, config_dir

    done_file = os.path.join(config_dir(), "nfo-codecs-corrected.json")
    cfg = config.current()
    if os.path.exists(done_file) or not cfg["write_nfo"]:
        return None
    found = _candidates()
    rows = [item for item in found if not item[1]["locked"]]
    changed = {"movies": [], "tv_episodes": []}
    away = failed = 0
    if rows:
        job = work_track.Tracked("nfo-codecs", "Correcting the audio codec in .nfo files", len(rows))
        for index, (table, row) in enumerate(rows, start=1):
            try:
                result = _correct(table, row, cfg["nfo_backup"])
                if result is None:
                    away += 1
                elif result:
                    changed[table].append(row["id"])
            except Exception as exc:
                failed += 1
                logger.info("the audio codec in %s was not corrected: %s", row["nfo_path"], exc)
            job.update(index, f"Read {index} of {len(rows)} .nfo files, {sum(map(len, changed.values()))} corrected")
        sent = _tell_players(changed["movies"])
        job.finish("completed", _summary(changed, len(found) - len(rows), away, failed, sent), len(rows))
    if not away:             # a folder that is offline now is read again after the next start
        atomic_write(done_file, json.dumps({"movies": len(changed["movies"]), "episodes": len(changed["tv_episodes"])}))
    return {"movies": len(changed["movies"]), "episodes": len(changed["tv_episodes"])}


def _count(number, noun):
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _summary(changed, locked, away, failed, sent):
    text = f"Audio codec corrected in the .nfo of {_count(len(changed['movies']), 'movie')} and {_count(len(changed['tv_episodes']), 'episode')}"
    if sent:
        text += f". The movies are refreshed in {', '.join(sent)}"
    if locked:
        text += f". {_count(locked, 'locked item')} left alone"
    if away:
        text += f". {_count(away, 'file')} could not be reached and will be tried after the next start"
    if failed:
        text += f". {_count(failed, 'file')} could not be read or written"
    return text


def _tell_players(movie_ids):
    """Refresh the corrected movies in the players, when Settings asks for a refresh of items with new metadata. Not the
    episodes: there can be thousands, and Kodi would do nothing else for hours."""
    from curator import scan_refresh
    from curator.library_queue import queue_refresh

    if not movie_ids or "metadata" not in scan_refresh.wanted("movies") or scan_refresh.dry_run("movies"):
        return []
    try:
        return queue_refresh("movies", scan_refresh.targets([f"movie:{item}" for item in movie_ids]))[0]
    except Exception:
        logger.exception("the corrected movies were not queued for the players")
        return []


def start():
    def work():
        try:
            run_once()
        except Exception:
            logger.exception("could not correct the audio codec in the .nfo files")

    threading.Thread(target=work, name="nfo-codecs", daemon=True).start()
