"""Spike #5 — responses & OpenAPI equivalence for class-based handlers.

Findings: spikes/fastapi-compat/05-responses-openapi.md
"""
import pytest
from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import (HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, StreamingResponse)
from fastapi.testclient import TestClient
from pydantic import BaseModel

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


class ItemOut(BaseModel):
    name: str
    price: float


class ItemFull(BaseModel):
    name: str
    price: float
    secret_cost: float


def test_response_model_filters_fields():
    app = FastAPI()

    @app.get("/item", response_model=ItemOut)
    def item():
        return ItemFull(name="a", price=3.0, secret_cost=1.25)

    r = TestClient(app).get("/item")
    assert r.json() == {"name": "a", "price": 3.0}  # secret_cost filtered


def test_status_code_and_return_annotation_inference():
    app = FastAPI()

    @app.post("/make", status_code=201)
    def make() -> ItemOut:
        return ItemOut(name="x", price=1.0)

    c = TestClient(app)
    assert c.post("/make").status_code == 201
    op = c.get("/openapi.json").json()["paths"]["/make"]["post"]
    assert "201" in op["responses"]


def test_response_classes():
    app = FastAPI()

    @app.get("/txt", response_class=PlainTextResponse)
    def txt():
        return "hello"

    @app.get("/html", response_class=HTMLResponse)
    def html():
        return "<b>hi</b>"

    @app.get("/redir")
    def redir():
        return RedirectResponse("/txt", status_code=307)

    @app.get("/raw")
    def raw():
        return JSONResponse({"custom": True}, status_code=202,
                            headers={"x-extra": "1"})

    c = TestClient(app)
    assert c.get("/txt").headers["content-type"].startswith("text/plain")
    assert c.get("/html").headers["content-type"].startswith("text/html")
    assert c.get("/redir", follow_redirects=False).status_code == 307
    r = c.get("/raw")
    assert r.status_code == 202 and r.headers["x-extra"] == "1"


def test_background_tasks_run_after_response():
    done = []
    app = FastAPI()

    @app.post("/job")
    def job(tasks: BackgroundTasks):
        tasks.add_task(done.append, "ran")
        return {"queued": True}

    with TestClient(app) as c:
        assert c.post("/job").json() == {"queued": True}
        assert done == ["ran"]  # TestClient runs background tasks synchronously


def test_streaming_response():
    app = FastAPI()

    @app.get("/stream")
    def stream():
        return StreamingResponse(iter([b"a", b"b"]), media_type="text/plain")

    assert TestClient(app).get("/stream").content == b"ab"


# ---------- OpenAPI equivalence: functions vs class controllers ----------

def build_function_app() -> FastAPI:
    app = FastAPI(title="T", version="1.0")

    @app.get("/items/{item_id}", response_model=ItemOut, tags=["items"])
    def read(item_id: int, q: str = "x"):
        return ItemFull(name="n", price=1.0, secret_cost=0.5)

    @app.post("/items", response_model=ItemOut, status_code=201, tags=["items"])
    def create(item: ItemOut):
        return item

    return app


class ItemsController:
    def read(self, item_id: int, q: str = "x"):
        return ItemFull(name="n", price=1.0, secret_cost=0.5)

    def create(self, item: ItemOut):
        return item


def build_class_app() -> FastAPI:
    app = FastAPI(title="T", version="1.0")
    ctrl = ItemsController()
    app.get("/items/{item_id}", response_model=ItemOut, tags=["items"])(ctrl.read)
    app.post("/items", response_model=ItemOut, status_code=201,
             tags=["items"])(ctrl.create)
    return app


def test_openapi_identical_function_vs_class():
    a = build_function_app().openapi()
    b = build_class_app().openapi()
    assert a == b  # byte-equivalent schema: paths, params, responses, models


def test_docs_pages_served():
    c = TestClient(build_function_app())
    assert c.get("/docs").status_code == 200
    assert c.get("/redoc").status_code == 200
    assert c.get("/openapi.json").status_code == 200


def test_openapi_operation_id_from_function_name():
    app = build_function_app()
    op = app.openapi()["paths"]["/items/{item_id}"]["get"]
    assert op["operationId"].startswith("read")
    # Controller methods must therefore produce stable, unique method names:
    # operationId derives from the callable's __name__ (the method name).
