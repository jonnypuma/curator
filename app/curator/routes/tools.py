"""Library tools: bulk duplicate cleanup, activity history, integrity schedule, disk alert and the upgrade wishlist."""
import uuid

from fastapi import APIRouter
from pydantic import BaseModel

from resonance.errors import AppError

router = APIRouter()


class CleanupPreview(BaseModel):
    media: list[str] = ["movies", "tv", "music"]
    include_upgrades: bool = False


class CleanupRun(BaseModel):
    token: str
    skip_groups: list[str] = []


@router.get("/cleanup")
def cleanup_status():
    from curator import bulk_cleanup

    return bulk_cleanup.status()


@router.post("/cleanup/preview")
def cleanup_preview(body: CleanupPreview):
    from curator import bulk_cleanup

    if not bulk_cleanup.start_preview(body.media, body.include_upgrades):
        raise AppError("A cleanup is already running", 409)
    return bulk_cleanup.status()


@router.post("/cleanup/run")
def cleanup_run(body: CleanupRun):
    from curator import bulk_cleanup

    bulk_cleanup.start_run(body.token, body.skip_groups)
    return bulk_cleanup.status()


@router.get("/attention")
def attention_counts():
    """Tools, Needs attention: the counts the page cannot make from its own lists."""
    from curator import attention

    return attention.counts()


class LeftOutPaths(BaseModel):
    paths: list[str] = []


@router.get("/left-out")
def left_out_files():
    """Files a scan left out because they are too short to be a film or an episode."""
    from curator.video import config, left_out

    cfg = config.current()
    return {"items": left_out.items(), "min_movie_minutes": cfg.get("min_movie_minutes"),
            "min_episode_minutes": cfg.get("min_episode_minutes")}


@router.post("/left-out/allow")
def left_out_allow(body: LeftOutPaths):
    """Add anyway: let these files in and scan their folders."""
    from curator.video import left_out

    if not body.paths:
        raise AppError("Choose a file to add", 400)
    allowed, queued = left_out.allow(body.paths)
    if not allowed:
        raise AppError("That file is no longer in the list", 404)
    return {"allowed": allowed, "queued": queued}


class EditionIds(BaseModel):
    ids: list[str] = []


@router.get("/wrong-editions")
def wrong_edition_list():
    """Movies saved with an edition their file does not have."""
    from curator.video import wrong_editions

    return wrong_editions.items()


@router.post("/wrong-editions/fix")
def wrong_editions_fix(body: EditionIds):
    """Correct the edition of the chosen movies, in the library and in their .nfo."""
    from curator.video import work_track, wrong_editions

    ids = _movie_ids(body.ids)
    with work_track.job("edition-fix", f"Correcting the edition of {len(ids)} movies", len(ids)):
        return wrong_editions.fix(ids)


@router.post("/wrong-editions/keep")
def wrong_editions_keep(body: EditionIds):
    """The saved edition is right: lock it, so it is not listed again and nothing changes it."""
    from curator.video import wrong_editions

    return {"kept": wrong_editions.keep(_movie_ids(body.ids))}


def _movie_ids(values):
    ids = []
    for value in values:
        try:
            ids.append(str(uuid.UUID(str(value))))
        except ValueError as exc:
            raise AppError("Unknown movie", 400) from exc
    if not ids:
        raise AppError("Choose a movie first", 400)
    return list(dict.fromkeys(ids))


@router.get("/changes")
def what_changed(days: int = 7):
    """Added items, deletes and renames, replaced artwork and failed jobs of the last days."""
    from curator import changes

    return changes.collect(days)


@router.get("/history")
def activity_history(search: str = "", action: str = "", limit: int = 200, offset: int = 0):
    from resonance import history

    return history.entries(search, action, limit, offset)


class WishlistSearch(BaseModel):
    items: list[dict] = []


@router.get("/wishlist")
def wishlist_list():
    from curator import wishlist

    return wishlist.listing()


@router.post("/wishlist/search")
def wishlist_search(body: WishlistSearch):
    from curator import wishlist

    return wishlist.search(body.items)


class ShowPair(BaseModel):
    left_id: str
    right_id: str


# Before the route that takes a show id, or "groups" would be read as one.
@router.get("/twin-shows/groups")
def twin_shows_groups():
    from curator.video import show_merge

    return {"groups": show_merge.groups()}


@router.get("/twin-shows/{show_id}")
def twin_shows(show_id: str):
    from curator.routes.scrape import _uuid
    from curator.video import copies

    return {"shows": copies.twin_cards(str(_uuid(show_id)))}


@router.post("/twin-shows/dismiss")
def twin_shows_dismiss(body: ShowPair):
    from curator.routes.scrape import _uuid
    from curator.video import copies

    return copies.dismiss_shows(str(_uuid(body.left_id)), str(_uuid(body.right_id)))


@router.post("/twin-shows/restore")
def twin_shows_restore(body: ShowPair):
    from curator.routes.scrape import _uuid
    from curator.video import copies

    return copies.restore_shows(str(_uuid(body.left_id)), str(_uuid(body.right_id)))


@router.get("/why/{kind}/{item_id}")
def why_row(kind: str, item_id: str):
    """Why this row has its status and its pills, and what was sent to the players for it."""
    from curator import why
    from curator.routes.scrape import _uuid

    return why.explain(kind, str(_uuid(item_id)))


class ShowMerge(BaseModel):
    keep_id: str
    drop_ids: list[str]
    remove_folder: bool = True
    clashes: str = "leave"


class ShowMergeAll(BaseModel):
    groups: list[ShowMerge]
    remove_folder: bool = True
    clashes: str = "leave"


@router.post("/twin-shows/merge-preview")
def twin_shows_merge_preview(body: ShowMerge):
    from curator.routes.scrape import _uuid
    from curator.video import show_merge

    keep = str(_uuid(body.keep_id))
    return {"plans": [show_merge.summary(show_merge.plan(keep, str(_uuid(drop)))) for drop in body.drop_ids]}


def _queue_show_merge(keep_id, drop_ids, remove_folder, clashes):
    """Check and queue one merge. Returns started, queued or duplicate."""
    from curator.routes.scrape import _uuid
    from curator.video import show_merge
    from resonance import scan_queue

    keep = str(_uuid(keep_id))
    drops = [str(_uuid(drop)) for drop in drop_ids]
    if not drops:
        raise AppError("Pick the folder to merge", 400)
    title = ""
    for drop in drops:
        title = show_merge.plan(keep, drop)["keep"]["title"]
    dest = keep + ("" if remove_folder else show_merge.KEEP_FOLDER) + (show_merge.BEST if clashes == "best" else "")
    return scan_queue.submit({"kind": "files", "op": "merge", "media": "show", "ids": drops, "dest": dest,
                              "label": f"Merge show folders: {title or 'show'}"})


@router.post("/twin-shows/merge")
def twin_shows_merge(body: ShowMerge):
    from curator.video import files

    outcome = _queue_show_merge(body.keep_id, body.drop_ids, body.remove_folder, body.clashes)
    if outcome == "duplicate":
        raise AppError("That merge is already queued", 409)
    return {"status": outcome, "files": files.status(include_log=False)}


@router.post("/twin-shows/merge-all")
def twin_shows_merge_all(body: ShowMergeAll):
    """Queue one merge per show. A show that cannot be merged is reported and the others still go."""
    queued, errors = 0, []
    for group in body.groups:
        try:
            if _queue_show_merge(group.keep_id, group.drop_ids, body.remove_folder, body.clashes) != "duplicate":
                queued += 1
        except AppError as exc:
            errors.append(str(exc))
    return {"queued": queued, "errors": errors}


@router.get("/twin-artists/{artist_id}")
def twin_artists(artist_id: str):
    from resonance import library

    return {"artists": library.artist_twin_cards(artist_id)}


@router.post("/twin-artists/dismiss")
def twin_artists_dismiss(body: ShowPair):
    from resonance import library

    return {"artists": library.dismiss_artist_twins(body.left_id, body.right_id)}


@router.post("/twin-artists/restore")
def twin_artists_restore(body: ShowPair):
    from resonance import library

    return {"artists": library.restore_artist_twins(body.left_id, body.right_id)}


class AlbumIds(BaseModel):
    ids: list[str] = []


@router.get("/wrong-tags")
def wrong_tag_list():
    """Albums whose folder name and album title disagree."""
    from resonance import wrong_tags

    return wrong_tags.items()


@router.post("/wrong-tags/keep")
def wrong_tags_keep(body: AlbumIds):
    """The title is right: not listed again until the folder or the title changes."""
    from curator.routes.scrape import _uuid
    from resonance import wrong_tags

    return {"kept": wrong_tags.keep([str(_uuid(album)) for album in body.ids])}


class ScheduleChange(BaseModel):
    key: str
    mode: str
    time: str = "03:00"
    weekday: int = 0
    day: int = 1
    cron: str = ""


class ScheduleKey(BaseModel):
    key: str


class ScheduleSwitch(BaseModel):
    what: str
    on: bool


@router.get("/schedules")
def schedules_list():
    """Every schedule with its next run, the next one first."""
    from curator import schedules

    return schedules.listed()


@router.post("/schedules/change")
def schedules_change(body: ScheduleChange):
    from curator import schedules

    schedules.change(body.key, {"mode": body.mode, "time": body.time, "weekday": body.weekday, "day": body.day, "cron": body.cron})
    return schedules.listed()


@router.post("/schedules/remove")
def schedules_remove(body: ScheduleKey):
    from curator import schedules

    schedules.remove(body.key)
    return schedules.listed()


@router.post("/schedules/switch")
def schedules_switch(body: ScheduleSwitch):
    from curator import schedules

    schedules.switch(body.what, body.on)
    return schedules.listed()


@router.get("/journeys")
def journeys(active: bool = False, limit: int = 100, stamp: str = ""):
    """Each imported item's path from the webhook to the player library updates, newest first.

    stamp is the one the last answer carried: when nothing has moved since, the answer is only {"unchanged": true}, so
    the open window's 3-second refresh does not resend the whole list."""
    from curator import journey

    now = journey.stamp()
    if stamp and stamp == now:
        return {"unchanged": True, "stamp": now}
    return {"journeys": journey.recent(active_only=active, limit=max(1, min(int(limit), 300))), "stamp": now}


@router.post("/journeys/clear")
def journeys_clear():
    from curator import journey

    return {"removed": journey.clear_finished()}
