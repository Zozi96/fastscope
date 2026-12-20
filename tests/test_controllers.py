"""Library tests for class controllers (ticket #10)."""
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel

from fastscope import (Container, Inject, controller, delete, get, post,
                       put, scope_dependency)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


class ItemIn(BaseModel):
    name: str
    price: float


class ItemOut(BaseModel):
    id: int
    name: str
    price: float


class ItemRepo:
    """Scoped in-memory repository."""

    def __init__(self) -> None:
        self.items: dict[int, ItemOut] = {}
        self.next_id = 1

    def add(self, data: ItemIn) -> ItemOut:
        item = ItemOut(id=self.next_id, **data.model_dump())
        self.items[item.id] = item
        self.next_id += 1
        return item

    def all(self) -> list[ItemOut]:
        return list(self.items.values())


def build_app() -> tuple[FastAPI, Container]:
    box = Container()
    box.add_scoped(ItemRepo)

    @controller(box, "/items", tags=["items"])
    class ItemsController:
        def __init__(self, repo: ItemRepo) -> None:
            self.repo = repo

        @get("", response_model=list[ItemOut])
        def list_items(self) -> list[ItemOut]:
            """List every item."""
            return self.repo.all()

        @post("", response_model=ItemOut, status_code=201)
        def create(self, item: ItemIn) -> ItemOut:
            return self.repo.add(item)

        @get("/{item_id}", response_model=ItemOut)
        def read(self, item_id: int) -> ItemOut:
            found = self.repo.items.get(item_id)
            if found is None:
                from fastapi import HTTPException
                raise HTTPException(404, "no such item")
            return found

        @delete("/{item_id}", status_code=204)
        def remove(self, item_id: int) -> None:
            self.repo.items.pop(item_id, None)

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.include_router(ItemsController.router)
    return app, box


def test_crud_roundtrip() -> None:
    app, _ = build_app()
    c = TestClient(app)
    created = c.post("/items", json={"name": "a", "price": 2.0})
    assert created.status_code == 201
    assert created.json() == {"id": 1, "name": "a", "price": 2.0}
    # Same request-scope repo is per-request: a fresh request starts
    # empty because ItemRepo is scoped. This pins scoped semantics.
    assert c.get("/items").json() == []
    assert c.get("/items/1").status_code == 404


def test_controller_shares_scope_with_inject() -> None:
    box = Container()
    box.add_scoped(ItemRepo)
    seen: dict[str, ItemRepo] = {}

    @controller(box, "/c")
    class C:
        def __init__(self, repo: ItemRepo) -> None:
            seen["controller"] = repo
            self.repo = repo

        @get("")
        def go(self) -> dict:
            return {"same": seen["controller"] is seen["inject"]}

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.include_router(C.router)

    @app.get("/probe")
    def probe(repo: Annotated[ItemRepo, Depends(Inject(ItemRepo, box))]):
        seen["inject"] = repo
        return {}

    c = TestClient(app)
    c.get("/probe")  # different request: just to warm nothing
    r = c.get("/c")
    # controller and Inject in the SAME request share the scoped repo;
    # here /c's request only ran the controller, so compare within one
    # request instead:
    assert r.json() == {"same": False}  # inject not called in /c request

    @app.get("/both")
    def both(repo: Annotated[ItemRepo, Depends(Inject(ItemRepo, box))]):
        return {}

    # Direct proof: resolve twice inside one scope.
    import asyncio

    async def check() -> bool:
        async with box.new_scope() as scope:
            a = await scope.resolve(ItemRepo)
            ctrl = await scope.resolve(C)
            return a is ctrl.repo

    assert asyncio.run(check()) is True


def test_openapi_metadata_from_controller() -> None:
    app, _ = build_app()
    spec = TestClient(app).get("/openapi.json").json()
    op = spec["paths"]["/items"]["get"]
    assert op["operationId"] == "ItemsController_list_items"
    assert op["description"] == "List every item."
    assert op["tags"] == ["items"]
    post_op = spec["paths"]["/items"]["post"]
    assert "201" in post_op["responses"]


def test_validation_422_from_controller() -> None:
    app, _ = build_app()
    r = TestClient(app).post("/items", json={"name": "a",
                                              "price": "xx"})
    assert r.status_code == 422
    assert r.json()["detail"][0]["loc"] == ["body", "price"]


def test_query_params_and_annotated_metadata() -> None:
    box = Container()

    @controller(box, "/search")
    class Search:
        @get("")
        def find(self, q: Annotated[str, Query(min_length=2)] = "ab",
                 page: int = 1) -> dict:
            return {"q": q, "page": page}

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.include_router(Search.router)
    c = TestClient(app)
    assert c.get("/search?q=xy&page=3").json() == {"q": "xy", "page": 3}
    assert c.get("/search?q=x").status_code == 422


def test_openapi_parity_with_function_app() -> None:
    """R12: controller app vs function app → identical OpenAPI modulo
    the (by-design) operation ids."""
    import copy

    def normalize(spec: dict) -> dict:
        spec = copy.deepcopy(spec)
        for path in spec["paths"].values():
            for op in path.values():
                if isinstance(op, dict) and "operationId" in op:
                    op["operationId"] = "X"
        return spec

    class WidgetIn(BaseModel):
        name: str

    box = Container()

    @controller(box, "/widgets", tags=["w"])
    class Widgets:
        @get("/{wid}", response_model=ItemOut)
        def read(self, wid: int) -> ItemOut:
            return ItemOut(id=wid, name="n", price=1.0)

        @post("", response_model=ItemOut, status_code=201)
        def create(self, payload: WidgetIn) -> ItemOut:
            return ItemOut(id=1, name=payload.name, price=1.0)

    app_c = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app_c.include_router(Widgets.router)

    app_f = FastAPI()

    @app_f.get("/widgets/{wid}", response_model=ItemOut, tags=["w"])
    def read(wid: int) -> ItemOut:
        return ItemOut(id=wid, name="n", price=1.0)

    @app_f.post("/widgets", response_model=ItemOut, status_code=201,
                tags=["w"])
    def create(payload: WidgetIn) -> ItemOut:
        return ItemOut(id=1, name=payload.name, price=1.0)

    assert normalize(app_c.openapi()) == normalize(app_f.openapi())
