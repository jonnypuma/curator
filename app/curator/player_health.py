"""Can each player read its own library right now?

A player can answer and still be unable to do a library update: Kodi answers every request while the MariaDB or
MySQL server behind its library is down, and each update then fails with "Internal error". One small read-only
question per player tells the two apart, so the update queue can hold what it has until the player is well again,
and say once what is wrong.
"""
from __future__ import annotations

import time

NAMES = {"kodi": "Kodi", "jellyfin": "Jellyfin", "emby": "Emby", "plex": "Plex"}
OK_FOR = 60          # a good answer is trusted this long; a bad one is asked again every time
_last = {}           # player -> {"at": time, "problem": text or None}


def _ask_kodi(cfg):
    from curator import notify

    target = notify._library_target(cfg)
    if not target:
        return None
    host, user, password = target
    try:
        notify.kodi_call(host, user, password, "JSONRPC.Ping", timeout=8)
    except RuntimeError as exc:
        return f"Kodi is not reachable. {exc}"
    try:
        notify.kodi_call(host, user, password, "VideoLibrary.GetTVShows", {"limits": {"start": 0, "end": 1}}, timeout=15)
    except RuntimeError as exc:
        return ("Kodi answers, but it cannot read its library database. Check that the MariaDB or MySQL server Kodi "
                f"uses is running and that Kodi can reach it. {exc}")
    return None


def _ask(player):
    from curator import automation, notify

    from curator import library_queue

    _saved, cfg = automation.current()
    if player not in library_queue.enabled_players(cfg):
        return None
    if player == "kodi":
        return _ask_kodi(cfg)
    try:
        notify.test(player)
    except RuntimeError as exc:
        return str(exc)
    return None


def problem(player, fresh=False):
    """What stops this player from updating its library, or None when it is well (or is not a player that is asked)."""
    if player not in NAMES:
        return None
    known = _last.get(player)
    now = time.time()
    if not fresh and known and known["problem"] is None and now - known["at"] < OK_FOR:
        return None
    try:
        found = _ask(player)
    except Exception:                  # a check that breaks must never stop an update
        found = None
    _last[player] = {"at": now, "problem": found}
    if player == "kodi":
        from curator import kodi_restart

        kodi_restart.watch(found)
    return found


def check_all():
    """Every player that is set up, asked now."""
    from curator import automation, library_queue

    _saved, cfg = automation.current()
    ready = [player for player in library_queue.enabled_players(cfg) if player in NAMES]
    waiting = {}
    for item in library_queue.failed_snapshot():
        waiting[item.get("player") or item.get("kind")] = waiting.get(item.get("player") or item.get("kind"), 0) + 1
    results = []
    for player in NAMES:
        if player not in ready:
            results.append({"player": player, "name": NAMES[player], "ok": None,
                            "message": "Not set up under Settings, Integrations.", "waiting": 0})
            continue
        found = problem(player, fresh=True)
        results.append({"player": player, "name": NAMES[player], "ok": found is None,
                        "message": found or "Answers and can read its library.", "waiting": int(waiting.get(player) or 0)})
    return results
