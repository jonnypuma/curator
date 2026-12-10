"""A YouTube cookies file for yt-dlp.

YouTube sometimes answers yt-dlp with "Sign in to confirm you're not a bot". yt-dlp then needs the cookies of a browser
that is signed in to YouTube, in the Netscape cookies.txt format. Curator runs in a container and cannot read a
browser, so the user exports that file and uploads it under Settings, General, YouTube sign-in. It is kept as
`<config>/youtube-cookies.txt`, readable by Curator only, and never logged or sent back to the browser.

Every yt-dlp run gets its own copy of the file: yt-dlp writes its cookies back when it ends, and trailers download
several at a time, so runs sharing one file could leave it half written.
"""
from __future__ import annotations

import datetime
import os
import subprocess
import tempfile

from resonance import paths
from resonance.errors import AppError

FILE_NAME = "youtube-cookies.txt"
MAX_BYTES = 1024 * 1024
# A short public video that has stayed up since 2005. The test only reads its title.
TEST_VIDEO = "jNQXAC9IVRw"
TEST_TIMEOUT = 60
SIGN_IN = "confirm you"          # "Sign in to confirm you're not a bot" (the apostrophe varies)


def path():
    return os.path.join(paths.config_dir(), FILE_NAME)


def present():
    return os.path.isfile(path())


def _cookie_lines(text):
    """The cookie rows of a Netscape cookies file: seven tab-separated fields; #HttpOnly_ rows count too."""
    rows = []
    for line in str(text or "").splitlines():
        line = line.strip("\r")
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line.strip() or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) == 7:
            rows.append(fields)
    return rows


def _youtube_rows(rows):
    return [row for row in rows if row[0].lstrip(".").lower().endswith(("youtube.com", "google.com"))]


def status():
    """Whether a cookies file is saved, when, and how many YouTube cookies it holds. Never the cookies themselves."""
    if not present():
        return {"present": False}
    try:
        with open(path(), encoding="utf-8", errors="replace") as handle:
            rows = _cookie_lines(handle.read())
        saved = datetime.datetime.fromtimestamp(os.path.getmtime(path())).astimezone().isoformat(timespec="seconds")
    except OSError as exc:
        return {"present": True, "error": f"The cookies file cannot be read: {exc.strerror or exc}"}
    return {"present": True, "saved_at": saved, "cookies": len(_youtube_rows(rows))}


def save(text):
    """Store an uploaded cookies.txt after checking it is one and holds YouTube cookies."""
    text = str(text or "")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise AppError("That file is too large for a cookies file", 400)
    rows = _cookie_lines(text)
    if not rows:
        raise AppError("That is not a cookies.txt file. Export the cookies in the Netscape format", 400)
    if not _youtube_rows(rows):
        raise AppError("That cookies file has no YouTube cookies. Export it from a browser tab signed in to YouTube", 400)
    target = path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".youtube-cookies-", dir=os.path.dirname(target))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text if text.endswith("\n") else text + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except OSError:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise
    return status()


def remove():
    if present():
        os.remove(path())
    return status()


def _with_cookies(command, copy):
    return [command[0], "--cookies", copy, *command[1:]]


def run(command, **kwargs):
    """subprocess.run for a yt-dlp command, with a private copy of the cookies file when there is one."""
    if not present():
        return subprocess.run(command, **kwargs)
    handle, copy = tempfile.mkstemp(prefix="curator-cookies-", suffix=".txt")
    try:
        with os.fdopen(handle, "wb") as out, open(path(), "rb") as source:
            out.write(source.read())
        os.chmod(copy, 0o600)
        return subprocess.run(_with_cookies(command, copy), **kwargs)
    finally:
        try:
            os.remove(copy)
        except OSError:
            pass


def hint(reason):
    """What to do when YouTube asked yt-dlp to sign in, or "" for any other failure."""
    if SIGN_IN not in str(reason or "").lower():
        return ""
    if present():
        return ("YouTube did not accept the saved cookies. Export a new cookies file from a signed-in browser and "
                "upload it under Settings, General, YouTube sign-in")
    return "Upload a YouTube cookies file under Settings, General, YouTube sign-in, so yt-dlp can sign in"


def test():
    """Ask yt-dlp for one video's title with the saved cookies."""
    from curator.video import trailers, ytdlp_update

    if not present():
        raise AppError("No cookies file is saved", 400)
    binary = ytdlp_update.binary()
    if not binary:
        raise AppError("yt-dlp is not installed in the container", 500)
    command = [binary, "--simulate", "--no-playlist", "--no-warnings", "--print", "title",
               f"https://www.youtube.com/watch?v={TEST_VIDEO}"]
    try:
        result = run(command, capture_output=True, text=True, timeout=TEST_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise AppError(f"yt-dlp did not answer within {TEST_TIMEOUT} seconds", 502) from None
    if result.returncode != 0:
        raise AppError(trailers.ytdlp_failure("Test", result, binary), 502)
    title = (result.stdout or "").strip().splitlines()
    return {"message": f"yt-dlp reached YouTube with the cookies file{': ' + title[-1] if title else ''}."}
