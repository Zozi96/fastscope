"""Library tests for the FastAPI bridge (ticket #9): HTTPConnection
transport bridge, scope errors, threadpool parity, singleton stack."""
import threading
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient

from fastscope import (Container, Inject, ScopeNotOpenError,
                       container_lifespan, scope_dependency)


class Svc:
    def who(self) -> str:
        return "svc"


def make_app(box: Container) -> FastAPI:
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])

    @app.get("/svc")
    def svc(s: Annotated[Svc, Depends(Inject(Svc, box))]) -> dict:
        return {"who": s.who()}

    return app


def test_inject_http() -> None:
    box = Container()
    box.add_scoped(Svc)
    r = TestClient(make_app(box)).get("/svc")
    assert r.json() == {"who": "svc"}


def test_inject_missing_scope_raises_clear_error() -> None:
    box = Container()
    box.add_scoped(Svc)
    app = FastAPI()  # no scope_dependency wired

    @app.get("/svc")
    def svc(s: Annotated[Svc, Depends(Inject(Svc, box))]) -> dict:
        return {"who": s.who()}

    with pytest.raises(ScopeNotOpenError, match="scope_dependency"):
        TestClient(app, raise_server_exceptions=True).get("/svc")


def test_conn_param_not_in_openapi() -> None:
    box = Container()
    box.add_scoped(Svc)
    spec = TestClient(make_app(box)).get("/openapi.json").json()
    params = spec["paths"]["/svc"]["get"].get("parameters", [])
    assert params == []


def test_sync_factory_runs_off_event_loop_thread() -> None:
    ids: dict[str, int] = {}

    def make_svc() -> Svc:
        ids["factory"] = threading.get_ident()
        return Svc()

    async def probe() -> dict:
        ids["loop"] = threading.get_ident()
        return {}

    box = Container()
    box.register(make_svc, lifetime="scoped")
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.get("/probe")(probe)

    @app.get("/svc")
    def svc(v: Annotated[Svc, Depends(Inject(make_svc, box))]) -> dict:
        return {"who": v.who()}

    c = TestClient(app)
    c.get("/probe")
    assert c.get("/svc").json() == {"who": "svc"}
    assert ids["factory"] != ids["loop"]


def test_lifespan_helper_closes_singletons() -> None:
    closed: list[str] = []

    class Engine:
        async def aclose(self) -> None:
            closed.append("engine")

    box = Container()
    box.add_singleton(Engine)
    app = FastAPI(
        lifespan=lambda app: container_lifespan(box),
        dependencies=[Depends(scope_dependency(box))],
    )

    @app.get("/e")
    def e(engine: Annotated[Engine, Depends(Inject(Engine, box))]) -> dict:
        return {"ok": True}

    with TestClient(app) as c:
        assert c.get("/e").json() == {"ok": True}
        assert closed == []
    assert closed == ["engine"]


def test_scope_dependency_is_memoized() -> None:
    box = Container()
    assert scope_dependency(box) is scope_dependency(box)
