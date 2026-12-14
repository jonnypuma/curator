from fastapi import APIRouter
from pydantic import BaseModel

from resonance import trash
from resonance.errors import AppError

router = APIRouter()


class TrashIds(BaseModel):
    ids: list[str] = []


@router.get("/disk")
def disk_dashboard():
    from curator import disk

    return disk.dashboard()


@router.get("/trash")
def list_trash():
    on, days = trash.settings()
    rows = trash.items()
    return {"enabled": on, "days": days, "items": rows, "size_bytes": sum(int(row.get("size_bytes") or 0) for row in rows)}


# Restore, Delete and Empty start a job (Jobs panel) and answer at once; GET /trash/work tells how it went.
@router.post("/trash/restore")
def restore_trash(body: TrashIds):
    if not body.ids:
        raise AppError("Choose what to restore", 400)
    return trash.start_work("restore", body.ids)


@router.post("/trash/delete")
def delete_trash(body: TrashIds):
    if not body.ids:
        raise AppError("Choose what to delete", 400)
    return trash.start_work("delete", body.ids)


@router.post("/trash/empty")
def empty_trash():
    return trash.start_work("empty")


@router.get("/trash/work")
def trash_work():
    return trash.work_state()
