"""Spike #7 — cross-cutting: middleware, exception handlers, CORS, mounts.

Findings: spikes/fastapi-compat/07-crosscutting.md
"""
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from fastscope.di import Container, Inject, scope_dependency

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# ---------- middleware ----------

def test_pure_asgi_middleware_order_and_header():
    order = []

    class Tag:
        def __init__(self, app, name):
            self.app, self.name = app, name

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                order.append(f"{self.name}-in")

                async def send2(message):
                    if message["type"] == "http.response.start":
                        message["headers"].append(
                            (f"x-{self.name}".encode(), b"1"))
                    await send(message)

                await self.app(scope, receive, send2)
            else:
                await self.app(scope, receive, send)

    app = FastAPI()
    app.add_middleware(Tag, name="outer")
    app.add_middleware(Tag, name="inner")

    @app.get("/x")
    def x():
        return {}

    r = TestClient(app).get("/x")
    # Last added runs first (closest to the app).
    assert order == ["inner-in", "outer-in"]
    assert r.headers["x-inner"] == "1" and r.headers["x-outer"] == "1"


def test_basehttp_middleware_and_di_scope_state():
    # Does request.state (where the FastScope scope lives) survive
    # BaseHTTPMiddleware, which rebuilds the Request downstream?
    box = Container()

    class Svc:
        def who(self):
            return "scoped-svc"

    box.add_scoped(Svc)

    async def add_header(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["x-mw"] = "seen"
        return resp

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.add_middleware(BaseHTTPMiddleware, dispatch=add_header)

    @app.get("/svc")
    def svc(s: Annotated[Svc, Depends(Inject(Svc, box))]):
        return {"who": s.who()}

    r = TestClient(app).get("/svc")
    assert r.status_code == 200 and r.json() == {"who": "scoped-svc"}
    assert r.headers["x-mw"] == "seen"


# ---------- exception handlers ----------

class DomainError(Exception):
    def __init__(self, code):
        self.code = code


def test_custom_exception_handler():
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def handle(request: Request, exc: DomainError):
        return JSONResponse({"domain_error": exc.code}, status_code=409)

    @app.get("/boom")
    def boom():
        raise DomainError("dupe")

    r = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert r.status_code == 409 and r.json() == {"domain_error": "dupe"}


def test_http_exception_handler_override():
    app = FastAPI()

    @app.exception_handler(StarletteHTTPException)
    async def handle(request: Request, exc: StarletteHTTPException):
        return JSONResponse({"custom": exc.detail}, status_code=exc.status_code)

    @app.get("/missing")
    def missing():
        raise StarletteHTTPException(404, "gone-custom")

    r = TestClient(app, raise_server_exceptions=False).get("/missing")
    assert r.json() == {"custom": "gone-custom"}


def test_validation_error_handler_can_be_replaced_but_shape_is_users_risk():
    app = FastAPI()

    @app.exception_handler(RequestValidationError)
    async def handle(request: Request, exc: RequestValidationError):
        return JSONResponse({"my_errors": len(exc.errors())}, status_code=422)

    @app.get("/n/{x}")
    def n(x: int):
        return {}

    r = TestClient(app).get("/n/abc")
    assert r.json() == {"my_errors": 1}


def test_exception_in_scoped_dependency_reaches_handler_and_cleanup_runs():
    events = []

    class Res:
        async def aclose(self):
            events.append("closed")

    def boom_dep(res=None):
        raise DomainError("dep-fail")

    box = Container()
    box.add_scoped(Res)
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])

    @app.exception_handler(DomainError)
    async def handle(request: Request, exc: DomainError):
        return JSONResponse({"domain_error": exc.code}, status_code=409)

    @app.get("/x")
    def x(r: Annotated[Res, Depends(Inject(Res, box))],
          _=Depends(boom_dep)):
        return {}

    resp = TestClient(app, raise_server_exceptions=False).get("/x")
    assert resp.status_code == 409
    assert events == ["closed"]  # scope cleanup ran despite the failure


# ---------- CORS ----------

def test_cors_preflight_and_headers():
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["https://ok.example"],
                       allow_methods=["*"], allow_headers=["*"])

    @app.get("/x")
    def x():
        return {}

    c = TestClient(app)
    pre = c.options("/x", headers={
        "Origin": "https://ok.example",
        "Access-Control-Request-Method": "GET"})
    assert pre.status_code == 200
    assert pre.headers["access-control-allow-origin"] == "https://ok.example"
    r = c.get("/x", headers={"Origin": "https://ok.example"})
    assert r.headers["access-control-allow-origin"] == "https://ok.example"


# ---------- mounts / sub-applications ----------

def test_mounted_subapp_isolated_openapi_and_di():
    sub = FastAPI(title="sub")

    @sub.get("/inner")
    def inner():
        return {"app": "sub"}

    app = FastAPI(title="main")

    @app.get("/outer")
    def outer():
        return {"app": "main"}

    app.mount("/sub", sub)
    c = TestClient(app)
    assert c.get("/sub/inner").json() == {"app": "sub"}
    assert c.get("/outer").json() == {"app": "main"}
    # Sub-app keeps its own OpenAPI/docs under the mount.
    assert c.get("/sub/openapi.json").json()["info"]["title"] == "sub"
    main_paths = c.get("/openapi.json").json()["paths"]
    assert "/outer" in main_paths and "/sub/inner" not in main_paths


def test_app_level_dependencies_do_not_leak_into_mount():
    calls = []
    app = FastAPI(dependencies=[Depends(lambda: calls.append(1))])
    sub = FastAPI()

    @sub.get("/inner")
    def inner():
        return {}

    app.mount("/sub", sub)
    TestClient(app).get("/sub/inner")
    assert calls == []  # main app's dependencies do NOT run for the mount
