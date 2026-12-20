"""Spike #2 — routing & class controllers vs FastAPI internals.

Each test pins one routing behaviour FastScope controllers must respect.
Findings: spikes/fastapi-compat/02-routing.md
"""
import enum
import uuid
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from fastscope.di import Container, Inject, scope_dependency

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# ---------- include_router composition ----------

def test_include_router_prefix_tags_and_nesting():
    inner = APIRouter(prefix="/items", tags=["items"])

    @inner.get("/{item_id}")
    def read(item_id: int):
        return {"item_id": item_id}

    mid = APIRouter(prefix="/v1")
    mid.include_router(inner)
    app = FastAPI()
    app.include_router(mid, prefix="/api")
    c = TestClient(app)
    r = c.get("/api/v1/items/3")
    assert r.status_code == 200 and r.json() == {"item_id": 3}
    assert c.get("/openapi.json").json()["paths"]["/api/v1/items/{item_id}"]


def test_router_level_dependencies_run_for_included_routes():
    calls = []
    guard = APIRouter(dependencies=[Depends(lambda: calls.append(1))])

    @guard.get("/x")
    def x():
        return {}

    app = FastAPI()
    app.include_router(guard)
    TestClient(app).get("/x")
    assert calls == [1]


# ---------- path converters ----------

class Colour(enum.Enum):
    red = "red"
    blue = "blue"


def test_path_converters():
    app = FastAPI()

    @app.get("/files/{path:path}")
    def f(path: str):
        return {"path": path}

    @app.get("/u/{uid}")
    def u(uid: uuid.UUID):
        return {"uid": str(uid)}

    @app.get("/c/{colour}")
    def col(colour: Colour):
        return {"colour": colour.value}

    @app.get("/n/{x}")
    def n(x: float):
        return {"x": x}

    c = TestClient(app)
    assert c.get("/files/a/b/c.txt").json() == {"path": "a/b/c.txt"}
    uid = uuid.uuid4()
    assert c.get(f"/u/{uid}").json() == {"uid": str(uid)}
    assert c.get("/c/green").status_code == 422
    assert c.get("/c/red").json() == {"colour": "red"}
    assert c.get("/n/2.5").json() == {"x": 2.5}
    assert c.get("/n/abc").status_code == 422


def test_route_order_first_match_wins():
    app = FastAPI()

    @app.get("/things/me")
    def me():
        return {"who": "me"}

    @app.get("/things/{name}")
    def by_name(name: str):
        return {"who": name}

    c = TestClient(app)
    assert c.get("/things/me").json() == {"who": "me"}
    assert c.get("/things/other").json() == {"who": "other"}


def test_trailing_slash_redirect():
    app = FastAPI()

    @app.get("/slash/")
    def s():
        return {}

    c = TestClient(app, raise_server_exceptions=False)
    r = c.get("/slash", follow_redirects=False)
    assert r.status_code in (200, 307)
    assert c.get("/slash/").status_code == 200


def test_head_and_options_auto():
    # FINDING: a GET-only route answers NEITHER HEAD nor OPTIONS in this
    # FastAPI/Starlette version (both 405) — OPTIONS only appears via CORS
    # middleware or an explicit route. Controllers must not assume either.
    app = FastAPI()

    @app.get("/h")
    def h():
        return {"a": 1}

    c = TestClient(app)
    assert c.head("/h").status_code == 405
    assert c.options("/h").status_code == 405


# ---------- class methods as handlers ----------

class Ctrl:
    def __init__(self, prefix_note: str = "bound"):
        self.note = prefix_note

    def show(self, item_id: int, q: str = "d"):
        return {"item_id": item_id, "q": q, "note": self.note}

    async def ayshow(self, item_id: int):
        return {"item_id": item_id}


def test_bound_method_handler_keeps_params_and_openapi():
    ctrl = Ctrl()
    app = FastAPI()
    app.get("/m/{item_id}")(ctrl.show)
    app.get("/am/{item_id}")(ctrl.ayshow)
    c = TestClient(app)
    assert c.get("/m/5?q=z").json() == {"item_id": 5, "q": "z", "note": "bound"}
    assert c.get("/am/5").json() == {"item_id": 5}
    params = c.get("/openapi.json").json()["paths"]["/m/{item_id}"]["get"]["parameters"]
    assert {p["name"] for p in params} == {"item_id", "q"}


def test_unbound_class_registration_fails_signature():
    # Registering the raw class method without an instance leaves `self`
    # as a required parameter -> FastAPI treats it as a query param model
    # error at runtime; controllers must register bound methods or rewrite
    # the signature. This pins WHY ticket #10 needs signature rewriting.
    app = FastAPI()
    app.get("/raw/{item_id}")(Ctrl.show)
    c = TestClient(app, raise_server_exceptions=False)
    assert c.get("/raw/1").status_code == 422  # 'self' demanded as query param


# ---------- WebSocket routes ----------

def test_websocket_route_with_dependency():
    app = FastAPI()

    async def ws_dep():
        return "dep-value"

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, v: str = Depends(ws_dep)):
        await websocket.accept()
        await websocket.send_text(v)
        await websocket.close()

    with TestClient(app).websocket_connect("/ws") as s:
        assert s.receive_text() == "dep-value"


# ---------- custom APIRoute ----------

def test_custom_route_class_sees_every_route():
    seen = []

    class LoggingRoute(APIRoute):
        def get_route_handler(self):
            original = super().get_route_handler()

            async def handler(request: Request):
                seen.append(request.url.path)
                return await original(request)

            return handler

    router = APIRouter(route_class=LoggingRoute)

    @router.get("/logged")
    def logged():
        return {}

    app = FastAPI()
    app.include_router(router)
    TestClient(app).get("/logged")
    assert seen == ["/logged"]


def test_url_path_for_and_route_names():
    app = FastAPI()

    @app.get("/named", name="my_name")
    def named():
        return {}

    assert str(app.url_path_for("my_name")) == "/named"


# ---------- FastScope Inject through routing layers ----------

class Svc:
    def who(self):
        return "svc"


def test_inject_survives_include_router_and_prefix():
    box = Container()
    box.register(Svc)
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    router = APIRouter(prefix="/deep", tags=["deep"])

    @router.get("/svc")
    def get_svc(svc: Annotated[Svc, Depends(Inject(Svc, box))]):
        return {"who": svc.who()}

    app.include_router(router, prefix="/api")
    r = TestClient(app).get("/api/deep/svc")
    assert r.status_code == 200 and r.json() == {"who": "svc"}
