"""Restart a Kodi that answers but cannot read its library.

Curator cannot reach Docker, and does not need to: Kodi is told to quit (Application.Quit), and its container starts it
again when it has a restart policy. The same command closes a desktop Kodi, which then stays closed, so the automatic
restart is off until the user turns it on (notify setting kodi_restart).

player_health reports every answer of Kodi to watch(). The library queue, which asks an unwell Kodi again once a minute,
calls maybe_restart(). After a restart a thread follows Kodi until it can read its library, and says how it went.
"""
from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

MAX_TRIES = 2               # per outage: when the database server itself is down, restarting Kodi does not help
GAP = 3 * 3600              # seconds between two automatic restarts, also of two outages
DOWN_WAIT = 60              # how long Kodi may take to quit
BACK_WAIT = 300             # how long it may take to start and read its library
_POLL = 3

_lock = threading.Lock()
_state = {"since": 0.0, "tries": 0, "last": 0.0, "running": False}


class Playing(RuntimeError):
    """Something is playing on that Kodi."""


def _unreadable(problem):
    """Kodi itself answered that it cannot read its library. Not a Kodi that is off, and not one that is slow."""
    return "Kodi answered VideoLibrary." in str(problem or "")


def watch(problem, now=None):
    """Remember since when Kodi cannot read its library. A good answer ends the outage."""
    with _lock:
        if not problem:
            _state.update(since=0.0, tries=0)
        elif _unreadable(problem) and not _state["since"]:
            _state["since"] = time.time() if now is None else now


def _target():
    from curator import automation, notify

    _, cfg = automation.current()
    target = notify._library_target(cfg)
    if not target:
        raise RuntimeError("Kodi is not set up under Settings, Integrations.")
    return target


def _answers(target):
    from curator import notify

    try:
        notify.kodi_call(*target, "JSONRPC.Ping", timeout=5)
        return True
    except RuntimeError:
        return False


def _quit(target, careful):
    """Tell Kodi to quit, not while it plays something. careful also refuses when Kodi does not say whether it plays."""
    from curator import notify

    try:
        playing = notify.kodi_call(*target, "Player.GetActivePlayers", timeout=8)
    except RuntimeError:
        if careful:
            raise
        playing = []
    if playing:
        raise Playing("Something is playing on Kodi, so it was not restarted.")
    try:
        notify.kodi_call(*target, "Application.Quit", timeout=15)
    except RuntimeError:
        # Kodi can be gone before its answer is. When it still answers, it refused.
        if _answers(target):
            raise


def _note(outcome, text):
    from curator import work_log

    work_log.note("library", "kodi", "Restart", "Kodi · Restart", "", outcome, text)


def restart(reason="", careful=False):
    """Quit Kodi now and follow it in the background. Raises RuntimeError when it was not told to quit."""
    target = _target()
    with _lock:
        if _state["running"]:
            raise RuntimeError("Kodi is already being restarted.")
        _state["running"] = True
    try:
        _quit(target, careful)
        with _lock:
            _state["last"] = time.time()
        _note("noted", f"Kodi was told to quit, so that its container starts it again. {reason}".strip())
        threading.Thread(target=_follow, args=(target,), name="kodi-restart", daemon=True).start()
    except BaseException:
        with _lock:
            _state["running"] = False
        raise


def _wait(check, seconds):
    end = time.time() + seconds
    while True:
        if check():
            return True
        if time.time() >= end:
            return False
        time.sleep(_POLL)


def _follow(target):
    try:
        outcome, text = _result(target)
        _note(outcome, text)
        if outcome == "error":
            from curator import notify
            from resonance.connections import note

            note("kodi", text)
            notify.announce("failed", text)
        else:
            from curator import library_queue
            from resonance.connections import clear

            clear("kodi")
            library_queue.recheck("kodi")
    except Exception:
        logger.exception("could not follow the Kodi restart")
    finally:
        with _lock:
            _state["running"] = False


def _result(target):
    from curator import player_health

    went = _wait(lambda: not _answers(target), DOWN_WAIT)
    if went and not _wait(lambda: _answers(target), BACK_WAIT):
        return "error", (f"Kodi quit but did not start again within {BACK_WAIT // 60} minutes. Start it yourself. Its container "
                         "needs a restart policy, such as restart: unless-stopped, to start again by itself.")
    # Not seen to go away: it can be back within one poll, so its library decides.
    if _wait(lambda: player_health.problem("kodi", fresh=True) is None, BACK_WAIT if went else 0):
        return "done", "Kodi restarted and can read its library."
    if not went:
        return "error", "Kodi was told to quit but kept running, and it still cannot read its library. Restart its container yourself."
    return "error", ("Kodi restarted but still cannot read its library. Check that the MariaDB or MySQL server it uses is "
                     "running, then see kodi.log.")


def maybe_restart(now=None):
    """The automatic restart. Returns True when Kodi was told to quit. Never raises."""
    try:
        from curator import automation

        _, cfg = automation.current()
        if not cfg.get("kodi_restart"):
            return False
        now = time.time() if now is None else now
        minutes = int(cfg.get("kodi_restart_after") or 60)
        with _lock:
            since, tries, last = _state["since"], _state["tries"], _state["last"]
            due = (since and not _state["running"] and tries < MAX_TRIES
                   and now - since >= minutes * 60 and (not last or now - last >= GAP))
        if not due:
            return False
        from curator import player_health

        # The last answer may be that Kodi is off: only one that answers and cannot read is restarted.
        if not _unreadable((player_health._last.get("kodi") or {}).get("problem")):
            return False
        number = tries + 1
        started = _restart_or_note(
            f"It could not read its library for {int((now - since) // 60)} minutes (automatic restart {number} of {MAX_TRIES}).")
        with _lock:
            _state.update(tries=number, last=now)       # a refusal counts too, or it would be asked every minute
        return started
    except Playing:
        logger.info("Kodi cannot read its library but is playing something; it is restarted later")
    except Exception:
        logger.exception("Kodi was not restarted")
    return False


def _restart_or_note(reason):
    try:
        restart(reason, careful=True)
        return True
    except Playing:
        raise
    except RuntimeError as exc:
        logger.warning("Kodi was not restarted: %s", exc)
        _note("error", f"Kodi was not restarted. {exc}")
        return False
