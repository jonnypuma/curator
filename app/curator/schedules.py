"""Every schedule on one page (Tools, Schedules): library scans, player library updates, backups and the smaller timers.

Each keeps its own place in the settings and its own runner (resonance/schedule.py, curator_schedule.py,
resonance/backup.py, digest.py and so on). This only lists them, says when each runs next, and changes the time of the
ones that run on a crontab."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from resonance.errors import AppError

logger = logging.getLogger(__name__)

PLAYERS = {"kodi": "Kodi", "emby": "Emby", "jellyfin": "Jellyfin", "plex": "Plex"}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _scan_key(item):
    return f"scan|{item.get('media') or 'music'}|{item.get('scan_mode')}|{item.get('cron')}"


def _player_key(item):
    return f"player|{item.get('player')}|{item.get('kind')}|{item.get('media')}|{item.get('cron')}"


def _cron_row(key, group, name, expr, on, note="", remove=True):
    """One schedule that runs on a crontab. on False: it is shown, with why it does not run, and has no next run."""
    from resonance import cron

    now = datetime.now(cron.get_timezone())
    return _row(key, group, name, cron.describe_cron(expr), cron.next_cron_run(expr, now=now, tz=now.tzinfo) if on else None,
                now, note=note, cron=expr, edit=True, remove=remove, on=on)


def _row(key, group, name, when, moment, now, note="", cron="", edit=False, remove=False, on=True, settings=None):
    from resonance import cron as cron_mod

    return {"key": key, "group": group, "name": name, "when": when, "cron": cron, "on": bool(on), "note": note,
            "next": moment.isoformat() if moment else None, "next_text": cron_mod.run_text(moment, now) if moment else "",
            "edit": edit, "remove": remove, "settings": settings or ""}


def _daily_next(schedule, now, last_day):
    """When a digest-like schedule ({every, hour, weekday}) runs next: at its hour, today or on its next day."""
    day = now.replace(hour=schedule["hour"], minute=0, second=0, microsecond=0)
    for step in range(9):
        moment = day + timedelta(days=step)
        if schedule["every"] == "week" and moment.weekday() != schedule["weekday"]:
            continue
        if step == 0 and (now.hour > schedule["hour"] or last_day == now.date().isoformat()):
            continue
        return max(moment, now)
    return None


def _daily_words(schedule):
    day = f"Every {WEEKDAYS[schedule['weekday']]}" if schedule["every"] == "week" else "Daily"
    return f"{day} at {schedule['hour']:02d}:00"


def _hours_words(hours):
    return "Every hour" if hours == 1 else f"Every {hours} hours"


def _scans(cfg, now):
    from resonance import cron

    on = bool(cfg.get("schedule_enabled"))
    note = "" if on else "Scan schedules are turned off"
    for item in cfg.get("scan_schedules") or []:
        view = cron.saved_schedule_summary(item, on)
        yield _cron_row(_scan_key(item), "Library scan", f"{view['media_label']}, {view['scan_label'].lower()}", item["cron"], on, note)


def _players(cfg, now):
    from curator import automation
    from curator.library_queue import enabled_players

    ready = enabled_players(automation.current()[1])
    for item in cfg.get("player_clean_schedules") or []:
        player = PLAYERS.get(item["player"], item["player"])
        on = item["player"] in ready
        work = "clean" if item["kind"] == "clean" else "update"
        yield _cron_row(_player_key(item), "Player", f"{player}, {item['media']} library {work}", item["cron"], on,
                        "" if on else f"{player} is switched off or not set up, so this is skipped")


def _backup(cfg, now):
    from resonance import cron

    on = bool(cfg.get("backup_enabled"))
    yield _cron_row("backup", "Backup", "Database backup", cron.get_effective_cron(cron.as_schedule(cfg, "backup")), on,
                    "" if on else "Backups are turned off", remove=False)


def _digest(cfg, now):
    from curator import digest

    schedule = digest.normalize(cfg.get("outbound_digest"))
    if schedule["every"] != "off":
        yield _row("digest", "Notification", "Library digest", _daily_words(schedule),
                   _daily_next(schedule, now, digest.last_day()), now, settings="notifications")


def _filter_actions(cfg, now):
    from curator import digest
    from resonance import db

    rows = db.fetchall("SELECT id, name, media, action, action_every, action_hour, action_weekday, action_last_day FROM saved_filters"
                       " WHERE action IS NOT NULL AND action_every <> 'off' AND media IN ('movies', 'tv') ORDER BY name")
    for row in rows:
        schedule = digest.normalize({"every": row["action_every"], "hour": row["action_hour"], "weekday": row["action_weekday"]})
        yield _row(f"filter|{row['id']}", "Saved filter", f"{row['name']}: {str(row['action']).replace('_', ' ').replace('-', ' ')}",
                   _daily_words(schedule), _daily_next(schedule, now, row.get("action_last_day") or ""), now,
                   note=f"Change it under Saved in the {'Movies' if row['media'] == 'movies' else 'TV shows'} list")


def _syncs(cfg, now):
    from curator import player_sync, trakt
    from curator.video import config

    video = config.current()
    hours = int(video.get("trakt_sync_hours") or 0)
    if hours:
        connected = bool(trakt.access_token())
        last = trakt.last_synced()
        due = datetime.fromtimestamp(last, now.tzinfo) + timedelta(hours=hours) if last else now
        yield _row("trakt", "Sync", "Trakt watched state", _hours_words(hours), max(due, now) if connected else None, now,
                   note="" if connected else "Trakt is not connected", on=connected, settings="sync")
    hours = int(video.get("watch_sync_hours") or 0)
    if hours:
        due = player_sync.next_timer_run()
        yield _row("watched", "Sync", "Watched state between players", _hours_words(hours),
                   datetime.fromtimestamp(due, now.tzinfo) if due else None, now, settings="sync")


def _imdb(cfg, now):
    from curator.video import config, imdb_data

    video = config.current()
    if not video.get("imdb_data"):
        return
    days = imdb_data.clamp_days(video.get("imdb_refresh_days"))
    age = imdb_data.age_seconds()
    due = now if age is None else now + timedelta(seconds=max(0, days * 86400 - age))
    yield _row("imdb", "Download", "IMDb data files", f"Every {days} days", due, now, settings="integrations")


def listed():
    """{"items", "timezone", "scans_on", "backup_on"}: every schedule, the next to run first and the ones that are off last."""
    from resonance import cron, settings

    cfg = settings.load()
    now = datetime.now(cron.get_timezone())
    items = []
    for part in (_scans, _players, _backup, _digest, _filter_actions, _syncs, _imdb):
        try:
            items.extend(part(cfg, now))
        except Exception:                       # one broken timer must not hide the others
            logger.exception("a part of the schedule list could not be read")
    items.sort(key=lambda row: (not row["on"], datetime.fromisoformat(row["next"]).timestamp() if row["next"] else float("inf"), row["name"]))
    return {"items": items, "timezone": cron.zone_label(now.tzinfo), "scans_on": bool(cfg.get("schedule_enabled")),
            "backup_on": bool(cfg.get("backup_enabled"))}


# ---- Changes

def _save(changes):
    """Write only these settings; everything else in settings.json stays as it is."""
    from resonance import settings

    settings.change(changes)


def _find(cfg, key):
    """(settings key, place in its list) of a saved scan or player schedule."""
    for name, make in (("scan_schedules", _scan_key), ("player_clean_schedules", _player_key)):
        for index, item in enumerate(cfg.get(name) or []):
            if make(item) == key:
                return name, index
    raise AppError("That schedule was changed or removed in the meantime. The list is read again.", 409)


def _new_cron(clock):
    from resonance import cron

    mode = str(clock.get("mode") or "").strip().lower()
    if mode not in {"daily", "weekly", "monthly", "custom"}:
        raise AppError("Choose daily, weekly, monthly or crontab", 400)
    expr = " ".join(str(clock.get("cron") or "").split()) if mode == "custom" else cron.get_effective_cron({
        "schedule_mode": mode, "schedule_time": clock.get("time"), "schedule_weekday": clock.get("weekday"), "schedule_day": clock.get("day")})
    if not cron.validate_cron(expr):
        raise AppError("A crontab needs five fields: minute hour day month weekday", 400)
    return mode, expr


def change(key, clock):
    """Give a schedule another time. clock is {mode: daily|weekly|monthly|custom, time, weekday (0 Sunday), day, cron}."""
    from resonance import settings

    mode, expr = _new_cron(clock)
    if key == "backup":
        fields = {"backup_mode": mode}
        if mode == "custom":
            fields["backup_cron"] = expr
        else:
            fields.update(backup_time=clock.get("time"), backup_weekday=clock.get("weekday") or 0, backup_day=clock.get("day") or 1)
        _save(fields)
        return
    cfg = settings.load()
    name, index = _find(cfg, key)
    items = [dict(item) for item in cfg[name]]
    items[index]["cron"] = expr
    make = _scan_key if name == "scan_schedules" else _player_key
    if any(make(item) == make(items[index]) for place, item in enumerate(items) if place != index):
        raise AppError("There is already such a schedule at that time", 409)
    _save({name: items})


def remove(key):
    from resonance import settings

    cfg = settings.load()
    name, index = _find(cfg, key)
    _save({name: [item for place, item in enumerate(cfg[name]) if place != index]})


def switch(what, on):
    """Turn all scan schedules, or the backup, on or off."""
    if what not in {"scan", "backup"}:
        raise AppError("Unknown schedule switch", 400)
    if what == "backup":
        return _save({"backup_enabled": bool(on)})
    from resonance import settings

    # With the list: settings from before there was one keep their single schedule only while the scheduler is on.
    _save({"schedule_enabled": bool(on), "scan_schedules": settings.load()["scan_schedules"]})
