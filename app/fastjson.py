"""Fast JSON for dict/list endpoint results (perf lane, 2026-12-05).

FastAPI runs every returned dict through jsonable_encoder (a recursive pure-Python walk, about 60% of the CPU of a
1500-row transaction list) and then json.dumps. Wrapping the endpoint so it returns an orjson Response directly skips
both. The bytes are the same JSON (compact separators, UTF-8, NaN as null as FastAPI already does). Anything orjson
cannot encode natively (Decimal, sets, pydantic models) falls back to jsonable_encoder per value, so the output of
every route stays what it was. Routes that declare a response_model, a response_class, or inject a `Response`
parameter (cookies, headers) are left alone."""
import functools
import inspect
import os

from fastapi.encoders import jsonable_encoder
from fastapi.datastructures import DefaultPlaceholder
from fastapi.routing import APIRoute, request_response
from starlette.responses import Response

try:
    import orjson
except ImportError:  # optional: without it nothing changes
    orjson = None



class FastJSONResponse(Response):
    media_type = "application/json"

    def render(self, content):
        return orjson.dumps(content, default=jsonable_encoder, option=orjson.OPT_NON_STR_KEYS)


def _wrap(fn, status):
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*a, **kw):
            out = await fn(*a, **kw)
            return FastJSONResponse(out, status_code=status) if isinstance(out, (dict, list)) else out
    else:
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            out = fn(*a, **kw)
            return FastJSONResponse(out, status_code=status) if isinstance(out, (dict, list)) else out
    return wrapper


def install(app):
    """Call once after every router is included. Returns how many routes were switched."""
    if orjson is None or os.environ.get("FLATSPLIT_FASTJSON", "1") == "0":  # =0 turns it off (A/B, rollback)
        return 0
    n = 0
    for r in app.routes:
        if not isinstance(r, APIRoute) or r.response_field is not None or r.dependant.call is None:
            continue
        if not isinstance(r.response_class, DefaultPlaceholder) or r.dependant.response_param_name:
            continue
        if inspect.isgeneratorfunction(r.dependant.call) or inspect.isasyncgenfunction(r.dependant.call):
            continue
        r.dependant.call = _wrap(r.dependant.call, r.status_code or 200)
        r.app = request_response(r.get_route_handler())
        n += 1
    return n
