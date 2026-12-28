"""A JSON reply for large lists that are already cleaned by db.clean.

Returning a dict makes FastAPI walk every value through jsonable_encoder first. For a library of tens of thousands of
albums that walk took longer than building the list. db.clean already leaves only JSON values, so they go straight to
json.dumps. The GZip middleware still compresses the reply.
"""
import gzip
import json
from decimal import Decimal
from uuid import UUID

from fastapi.responses import Response


def _fallback(value):
    """Anything db.clean left as it was, written the way jsonable_encoder would have."""
    if isinstance(value, (set, frozenset)):
        return list(value)
    if isinstance(value, UUID):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, Decimal):
        integral = value.to_integral_value()
        return int(value) if value == integral else float(value)      # as db.clean does
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def encode(value):
    """JSON bytes. Ids, dates and decimals need no db.clean first: the encoder asks for just those."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=_fallback, allow_nan=False).encode("utf-8")


def json_reply(value):
    return Response(content=encode(value), media_type="application/json")


def list_reply(request, key, rows, **rest):
    """{key: rows, ...rest} where rows is already JSON (resonance/kept_rows).

    Compressed here at the fastest level: these lists are up to 40 MB, and the level the middleware uses for every
    other reply spends more time on them than the smaller download saves."""
    body = b"{" + encode(key) + b":" + rows
    if rest:
        body += b"," + encode(rest)[1:-1]
    body += b"}"
    headers = {"Vary": "Accept-Encoding"}
    if "gzip" in (request.headers.get("accept-encoding") or "").lower():
        body = gzip.compress(body, 1)
        headers["Content-Encoding"] = "gzip"
    return Response(content=body, media_type="application/json", headers=headers)
