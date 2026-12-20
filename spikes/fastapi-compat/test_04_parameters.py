"""Spike #4 — parameters & validation surfaces.

Findings: spikes/fastapi-compat/04-parameters.md
"""
from typing import Annotated

import pytest
from fastapi import (Body, Cookie, Depends, FastAPI, File, Form, Header,
                     Path, Query, Request, Security, UploadFile, WebSocket)
from fastapi.security import OAuth2PasswordBearer, SecurityScopes
from fastapi.testclient import TestClient
from pydantic import BaseModel

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def test_all_param_sources_in_one_handler():
    app = FastAPI()

    @app.post("/combo/{pid}")
    def combo(
        pid: Annotated[int, Path(gt=0)],
        q: Annotated[str, Query(min_length=2)],
        x_token: Annotated[str, Header()],
        session: Annotated[str, Cookie()],
        payload: Annotated[dict, Body()],
    ):
        return {"pid": pid, "q": q, "x_token": x_token,
                "session": session, "payload": payload}

    r = TestClient(app).post(
        "/combo/4?q=abc", json={"k": 1},
        headers={"x-token": "T"}, cookies={"session": "S"})
    assert r.json() == {"pid": 4, "q": "abc", "x_token": "T",
                        "session": "S", "payload": {"k": 1}}


def test_422_error_shape_exact():
    app = FastAPI()

    @app.get("/n/{x}")
    def n(x: int):
        return {}

    r = TestClient(app).get("/n/abc")
    assert r.status_code == 422
    (err,) = r.json()["detail"]
    assert err["loc"] == ["path", "x"]
    assert err["type"] == "int_parsing"
    assert "msg" in err and "input" in err


class ItemIn(BaseModel):
    name: str
    price: float
    tags: list[str] = []


def test_pydantic_body_validation_and_defaults():
    app = FastAPI()

    @app.post("/items")
    def create(item: ItemIn):
        return item

    c = TestClient(app)
    ok = c.post("/items", json={"name": "a", "price": 2.5})
    assert ok.json() == {"name": "a", "price": 2.5, "tags": []}
    bad = c.post("/items", json={"name": "a", "price": "not-a-number"})
    assert bad.status_code == 422
    assert bad.json()["detail"][0]["loc"] == ["body", "price"]


def test_form_and_file_upload():
    app = FastAPI()

    @app.post("/up")
    def up(name: Annotated[str, Form()], f: Annotated[UploadFile, File()]):
        return {"name": name, "filename": f.filename}

    r = TestClient(app).post(
        "/up", data={"name": "n1"},
        files={"f": ("a.txt", b"hello", "text/plain")})
    assert r.json() == {"name": "n1", "filename": "a.txt"}


# ---------- special injections ----------

class ParamCarrier:
    """FastAPI class dependency: __init__ params ARE the API params."""

    def __init__(self, request: Request, q: str = "carrier",
                 x_mode: str = Header("plain")):
        self.path = request.url.path
        self.q = q
        self.mode = x_mode


def test_request_and_header_inside_class_dep_init():
    app = FastAPI()

    @app.get("/c")
    def c(carrier: ParamCarrier = Depends()):
        return {"path": carrier.path, "q": carrier.q, "mode": carrier.mode}

    r = TestClient(app).get("/c?q=z", headers={"x-mode": "fancy"})
    assert r.json() == {"path": "/c", "q": "z", "mode": "fancy"}


oauth = OAuth2PasswordBearer(tokenUrl="/token", scopes={"read": "r", "write": "w"})


def test_security_scopes_injection():
    # FINDING: SecurityScopes only carries the scopes when declared INSIDE
    # a dependency that is itself used via Security(..., scopes=[...]).
    # Declaring it directly on the endpoint yields an empty list.
    async def current_user(scopes: SecurityScopes,
                           token: str = Depends(oauth)):
        return {"scopes": scopes.scopes, "token": token}

    app = FastAPI()

    @app.get("/secure")
    def secure(user=Security(current_user, scopes=["read"])):
        return user

    r = TestClient(app).get("/secure", headers={"Authorization": "Bearer t1"})
    assert r.json() == {"scopes": ["read"], "token": "t1"}


def test_websocket_query_params():
    app = FastAPI()

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, token: str = Query("anon")):
        await websocket.accept()
        await websocket.send_text(token)
        await websocket.close()

    with TestClient(app).websocket_connect("/ws?token=sekret") as s:
        assert s.receive_text() == "sekret"


# ---------- params through FastScope Inject callables ----------

from fastscope.di import Container, Inject, scope_dependency  # noqa: E402


class Gate:
    def __call__(self, minimum: int = Query(0)):
        return minimum


def test_inject_callable_class_params_reach_openapi_and_filter():
    box = Container()
    box.register(Gate)
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])

    @app.get("/gated")
    def gated(minimum: Annotated[int, Depends(Inject(Gate, box))]):
        return {"minimum": minimum}

    c = TestClient(app)
    assert c.get("/gated?minimum=7").json() == {"minimum": 7}
    params = c.get("/openapi.json").json()["paths"]["/gated"]["get"]["parameters"]
    assert [p["name"] for p in params] == ["minimum"]


def test_annotated_metadata_preserved_through_layers():
    app = FastAPI()

    @app.get("/a")
    def a(page: Annotated[int, Query(ge=1, description="page number")] = 1):
        return {"page": page}

    c = TestClient(app)
    assert c.get("/a?page=0").status_code == 422
    p = c.get("/openapi.json").json()["paths"]["/a"]["get"]["parameters"][0]
    assert p["description"] == "page number"
