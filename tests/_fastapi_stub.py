"""Minimal stand-in for FastAPI, used ONLY when the real package is not installed (offline sandbox), so the HTTP
handlers can be called directly in tests. `call(app, "GET", "/api/x?y=1", user=..., headers=..., body=...)`.
With `pip install -r requirements.txt` the real FastAPI is used and these tests call the same handlers."""
import asyncio
import inspect
import re
import sys
import types
from urllib.parse import parse_qsl, urlsplit


class HTTPException(Exception):
    def __init__(self, status_code=400, detail=None, headers=None):
        super().__init__(detail)
        self.status_code, self.detail, self.headers = status_code, detail, headers


class _Dep:
    def __init__(self, fn):
        self.fn = fn


def Depends(fn=None):  # noqa: N802
    return _Dep(fn)


class _Header:
    def __init__(self, default=None):
        self.default = default


def Header(default=None, **_):  # noqa: N802
    return _Header(default)


class Response:
    def __init__(self, content=b"", status_code=200, headers=None, media_type=None, **_):
        self.body, self.status_code, self.headers, self.media_type = content, status_code, dict(headers or {}), media_type


class JSONResponse(Response):
    def __init__(self, content=None, status_code=200, headers=None, **_):
        super().__init__(content, status_code, headers, "application/json")


class FileResponse(Response):
    pass


class StreamingResponse(Response):
    pass


class _State:
    pass


class FastAPI:
    def __init__(self, *a, **k):
        self.routes = []
        self.state = _State()

    def _add(self, method, path):
        def deco(fn):
            rx = "^" + re.sub(r"\{(\w+)(?::path)?\}", r"(?P<\1>[^/]+)", path) + "$"
            self.routes.append((method, re.compile(rx), fn))
            return fn
        return deco

    def get(self, path, **_):
        return self._add("GET", path)

    def post(self, path, **_):
        return self._add("POST", path)

    def put(self, path, **_):
        return self._add("PUT", path)

    def head(self, path, **_):
        return self._add("HEAD", path)

    def patch(self, path, **_):
        return self._add("PATCH", path)

    def delete(self, path, **_):
        return self._add("DELETE", path)

    def websocket(self, path, **_):
        return self._add("WS", path)

    def middleware(self, *_):
        return lambda fn: fn

    def add_middleware(self, *a, **k):
        pass

    def mount(self, *a, **k):
        pass

    def exception_handler(self, *_):
        return lambda fn: fn


class Request:
    def __init__(self, app=None, headers=None, query=None):
        self.app, self.headers, self.query_params = app, dict(headers or {}), dict(query or {})


class WebSocket:
    pass


class WebSocketDisconnect(Exception):
    pass


class StaticFiles:
    def __init__(self, *a, **k):
        pass


class CORSMiddleware:
    pass


def install():
    try:
        import fastapi  # noqa: F401
        return
    except ImportError:
        pass
    m = types.ModuleType("fastapi")
    for n in ("FastAPI", "Depends", "Header", "HTTPException", "Request", "WebSocket", "WebSocketDisconnect"):
        setattr(m, n, globals()[n])
    m.__stub__ = True
    r = types.ModuleType("fastapi.responses")
    for n in ("Response", "JSONResponse", "FileResponse", "StreamingResponse"):
        setattr(r, n, globals()[n])
    st = types.ModuleType("fastapi.staticfiles")
    st.StaticFiles = StaticFiles
    mw = types.ModuleType("fastapi.middleware")
    cors = types.ModuleType("fastapi.middleware.cors")
    cors.CORSMiddleware = CORSMiddleware
    sys.modules.update({"fastapi": m, "fastapi.responses": r, "fastapi.staticfiles": st, "fastapi.middleware": mw,
                        "fastapi.middleware.cors": cors})


def call(app, method, url, user=None, headers=None, body=None):
    """-> (status, json-or-response). Dependencies that are Depends(...) get `user`."""
    from pydantic import BaseModel
    parts = urlsplit(url)
    path, query = parts.path, dict(parse_qsl(parts.query))
    for m, rx, fn in app.routes:
        mt = rx.match(path)
        if m != method or not mt:
            continue
        req = Request(app, headers, query)
        kwargs = {}
        try:
            import typing
            hints = typing.get_type_hints(fn)
        except Exception:  # noqa: BLE001
            hints = {}
        for name, p in inspect.signature(fn).parameters.items():
            ann = hints.get(name, p.annotation)
            if name in mt.groupdict():
                kwargs[name] = ann(mt.group(name)) if ann in (int, str) else mt.group(name)
            elif isinstance(p.default, _Dep):
                kwargs[name] = user
            elif ann is Request or ann == "Request":
                kwargs[name] = req
            elif isinstance(p.default, _Header):
                key = name.replace("_", "-").lower()
                kwargs[name] = next((v for k, v in (headers or {}).items() if k.lower() == key), p.default.default)
            elif inspect.isclass(ann) and issubclass(ann, BaseModel) and ann is not Request:
                kwargs[name] = ann(**(body or {}))
            elif name in query:
                kwargs[name] = ann(query[name]) if ann in (int, str, float) else query[name]
        try:
            res = asyncio.run(fn(**kwargs))
        except HTTPException as e:
            return e.status_code, {"detail": e.detail}
        if isinstance(res, Response):
            return res.status_code, res
        return 200, res
    raise LookupError(f"no route {method} {path}")
