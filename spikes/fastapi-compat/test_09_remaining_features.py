"""Spike #14b — remaining FastAPI/Starlette surface: HTTP methods,
StaticFiles, FileResponse, built-in middleware, include_in_schema,
WebSocket + FastScope DI scope interaction.

Findings: spikes/fastapi-compat/08-docs-and-remaining.md
"""
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Request, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from fastscope.di import Container, Inject, scope_dependency

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def test_all_http_methods():
    app = FastAPI()
    for name in ("get", "put", "patch", "delete", "post"):
        getattr(app, name)(f"/m/{name}")(lambda: {"ok": True})
    app.add_api_route("/m/options", lambda: {"ok": True}, methods=["OPTIONS"])
    c = TestClient(app)
    for name in ("get", "put", "patch", "delete", "post"):
        r = getattr(c, name)(f"/m/{name}")
        assert r.status_code == 200, name
    assert c.options("/m/options").status_code == 200


def test_static_files_mount(tmp_path):
    (tmp_path / "hello.txt").write_text("static-content")
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=tmp_path), name="static")
    c = TestClient(app)
    assert c.get("/static/hello.txt").text == "static-content"
    assert c.get("/static/nope.txt").status_code == 404


def test_file_response(tmp_path):
    f = tmp_path / "report.csv"
    f.write_text("a,b\n1,2\n")
    app = FastAPI()

    @app.get("/dl")
    def dl():
        return FileResponse(f, filename="report.csv")

    r = TestClient(app).get("/dl")
    assert r.text == "a,b\n1,2\n"
    assert "attachment" in r.headers["content-disposition"]


def test_gzip_middleware_compresses(tmp_path):
    app = FastAPI()
    app.add_middleware(GZipMiddleware, minimum_size=10)

    @app.get("/big")
    def big():
        return {"data": "x" * 500}

    with TestClient(app) as c:
        with c.stream("GET", "/big",
                      headers={"Accept-Encoding": "gzip"}) as r:
            raw = b"".join(r.iter_raw())
    assert len(raw) < 500  # actually compressed on the wire


def test_trusted_host_middleware():
    app = FastAPI()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["good.example"])

    @app.get("/x")
    def x():
        return {}

    bad = TestClient(app, raise_server_exceptions=False)
    assert bad.get("/x", headers={"host": "evil.example"}).status_code == 400
    good = TestClient(app, base_url="http://good.example")
    assert good.get("/x").status_code == 200


def test_https_redirect_middleware():
    app = FastAPI()
    app.add_middleware(HTTPSRedirectMiddleware)

    @app.get("/x")
    def x():
        return {}

    r = TestClient(app).get("/x", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"].startswith("https://")


def test_session_middleware_roundtrip():
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-secret")

    @app.get("/set")
    def set_(request: Request):
        request.session["n"] = 41
        return {}

    @app.get("/get")
    def get_(request: Request):
        return {"n": request.session.get("n")}

    c = TestClient(app)
    c.get("/set")
    assert c.get("/get").json() == {"n": 41}


def test_include_in_schema_false_hides_but_works():
    app = FastAPI()

    @app.get("/hidden", include_in_schema=False)
    def hidden():
        return {"secret": True}

    @app.get("/shown")
    def shown():
        return {}

    c = TestClient(app)
    assert c.get("/hidden").status_code == 200
    assert "/hidden" not in c.get("/openapi.json").json()["paths"]


# ---------- WebSocket + FastScope scope ----------

class WsSvc:
    def who(self):
        return "ws-scoped"


def test_known_gap_di_scope_breaks_over_websocket():
    # KNOWN GAP (feeds #9/#11): app-level dependencies DO run for
    # WebSocket routes, but FastAPI does not inject a `Request`-typed
    # parameter there — and both scope_dependency and the Inject wrapper
    # declare `request: Request`. The WS connection dies with TypeError.
    # The library needs transport-aware wrappers (Request for HTTP,
    # WebSocket for WS) over the same underlying ASGI scope state.
    box = Container()
    box.add_scoped(WsSvc)
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])

    @app.websocket("/ws")
    async def ws(websocket: WebSocket,
                 svc: Annotated[WsSvc, Depends(Inject(WsSvc, box))]):
        await websocket.accept()
        await websocket.send_text(svc.who())
        await websocket.close()

    with pytest.raises(TypeError):
        with TestClient(app).websocket_connect("/ws"):
            pass


def test_websocket_scope_workaround_via_websocket_state():
    # The workaround that proves the fix direction: a WS variant of the
    # scope dependency keyed on `websocket: WebSocket` works, because
    # WebSocket.state and Request.state wrap the same scope dict.
    from contextlib import asynccontextmanager

    box = Container()
    box.add_scoped(WsSvc)

    @asynccontextmanager
    async def ws_scope(websocket: WebSocket):
        async with box.new_scope() as scope:
            websocket.state.di_scope = scope
            yield scope

    async def get_svc(websocket: WebSocket):
        async with ws_scope(websocket) as scope:
            return await scope.resolve(WsSvc)

    app = FastAPI()

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, svc=Depends(get_svc)):
        await websocket.accept()
        await websocket.send_text(svc.who())
        await websocket.close()

    with TestClient(app).websocket_connect("/ws") as s:
        assert s.receive_text() == "ws-scoped"
