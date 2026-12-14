"""Show a background task in the Jobs panel (a `work_jobs` row), without ever failing the task.

Subtitle OCR and the video preview copy run in their own threads; this just mirrors their
progress. Every database error is swallowed so tests and tools without a database still work.
"""
import contextvars
import logging
import time
from contextlib import contextmanager

logger = logging.getLogger(__name__)


def record(kind, message, status="completed"):
    """Leave a finished entry in the Jobs list for something that took no time, like a saved subtitle."""
    item = Tracked(kind, message, 1)
    item.finish(status, message, 1)


class Tracked:
    def __init__(self, kind, message, total=0):
        self.kind, self.total, self.id = kind, int(total or 0), None
        self._last = 0.0
        try:
            from resonance import jobs

            row = jobs.begin_work(kind, message, self.total)
            self.id = row["id"] if row else None
        except Exception:
            logger.debug("job tracking unavailable", exc_info=True)

    def resumable(self, items=None, **args):
        """After a restart, start this job again with what it had not finished (resonance.job_resume)."""
        if self.id is None:
            return
        from resonance import job_resume

        job_resume.remember(self.id, self.kind, items, **args)

    def update(self, processed, message, force=False):
        if self.id is None:
            return
        now = time.monotonic()
        if not force and now - self._last < 1.0:
            return
        self._last = now
        try:
            from resonance import jobs

            jobs.touch_work(self.id, int(processed), message, "")
        except Exception:
            logger.debug("job tracking failed", exc_info=True)

    def finish(self, status, message, processed=None):
        """status: completed | cancelled | failed."""
        if self.id is None:
            return
        try:
            from resonance import jobs

            jobs.finish_work(self.id, status, message, processed)
        except Exception:
            logger.debug("job tracking failed", exc_info=True)


# An action of the page that works on many items (write .nfo files, delete from disk, a batch edit) runs inside job():
# it shows in the Jobs panel while the request works, and step() in the loop that does the work moves its count on.
# step() does nothing outside a job, so the same loop serves a single item, the background and the tests.
_current = contextvars.ContextVar("curator_work_job", default=None)


def _items(count):
    return f"{count} item{'' if count == 1 else 's'}"


@contextmanager
def job(kind, message, total=0, least=2):
    """A Jobs panel entry for the work inside the with block; none when it has fewer than least items."""
    if int(total or 0) < least:
        yield None
        return
    item = Tracked(kind, message, total)
    item.title, item.done, item.outcome = message, 0, ""
    token = _current.set(item)
    try:
        yield item
    except Exception as exc:
        item.finish("failed", f"{message}: {exc}", item.done)
        raise
    else:
        item.finish("completed", item.outcome or f"{message}: {_items(item.done or item.total)} done", item.done or item.total)
    finally:
        _current.reset(token)


def step(count=1):
    """One more item of the running job() is done."""
    item = _current.get()
    if item is None:
        return
    item.done += count
    item.update(item.done, f"{item.title} ({item.done}/{item.total})" if item.total else item.title)
