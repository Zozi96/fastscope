"""Library tests for ticket #12: overrides bridge (R13) and test
containers."""
from abc import ABC, abstractmethod
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from fastscope import (Container, Inject, controller, get,
                       scope_dependency)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


class Greeter(ABC):
    @abstractmethod
    def greet(self) -> str:
        ...


class RealGreeter(Greeter):
    def greet(self) -> str:
        return "real"


class FakeGreeter(Greeter):
    def greet(self) -> str:
        return "fake"


def build_app(box: Container) -> FastAPI:
    box.add_scoped(Greeter, RealGreeter)

    @controller(box, "/greet")
    class GreetController:
        def __init__(self, greeter: Greeter) -> None:
            self.greeter = greeter

        @get("")
        def go(self) -> dict:
            return {"greeting": self.greeter.greet()}

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.include_router(GreetController.router)

    @app.get("/direct")
    def direct(g: Annotated[Greeter, Depends(Inject(Greeter, box))]):
        return {"greeting": g.greet()}

    return app


def test_baseline_real_implementation() -> None:
    c = TestClient(build_app(Container()))
    assert c.get("/greet").json() == {"greeting": "real"}
    assert c.get("/direct").json() == {"greeting": "real"}


def test_dependency_overrides_by_type_with_class() -> None:
    app = build_app(Container())
    app.dependency_overrides[Greeter] = FakeGreeter
    c = TestClient(app)
    assert c.get("/direct").json() == {"greeting": "fake"}


def test_dependency_overrides_by_type_with_lambda_and_instance() -> None:
    app = build_app(Container())
    app.dependency_overrides[Greeter] = lambda: FakeGreeter()
    assert TestClient(app).get("/direct").json() == {"greeting": "fake"}

    app2 = build_app(Container())
    app2.dependency_overrides[Greeter] = FakeGreeter()
    assert TestClient(app2).get("/direct").json() == {"greeting": "fake"}


def test_container_override_reaches_controller_constructor() -> None:
    box = Container()
    app = build_app(box)
    c = TestClient(app)
    assert c.get("/greet").json() == {"greeting": "real"}
    with box.override(Greeter, FakeGreeter):
        assert c.get("/greet").json() == {"greeting": "fake"}
        assert c.get("/direct").json() == {"greeting": "fake"}
    assert c.get("/greet").json() == {"greeting": "real"}  # restored


def test_fresh_containers_do_not_share_singletons() -> None:
    class Counter:
        def __init__(self) -> None:
            self.n = 0

    def make_client() -> TestClient:
        box = Container()
        box.add_singleton(Counter)
        app = FastAPI(dependencies=[Depends(scope_dependency(box))])

        @app.get("/inc")
        def inc(counter: Annotated[Counter,
                                   Depends(Inject(Counter, box))]):
            counter.n += 1
            return {"n": counter.n}

        return TestClient(app)

    c1, c2 = make_client(), make_client()
    assert c1.get("/inc").json() == {"n": 1}
    assert c1.get("/inc").json() == {"n": 2}
    assert c2.get("/inc").json() == {"n": 1}  # isolated container
