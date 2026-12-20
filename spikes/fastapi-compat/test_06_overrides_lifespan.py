"""Spike #6 — dependency_overrides, TestClient behaviour, lifespan.

Findings: spikes/fastapi-compat/06-overrides-lifespan.md
"""
from contextlib import asynccontextmanager
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from fastscope.di import Container, Inject, scope_dependency

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# ---------- dependency_overrides: native ----------

def get_settings():
    return {"mode": "real"}


def test_override_native_dependency():
    app = FastAPI()

    @app.get("/s")
    def s(cfg=Depends(get_settings)):
        return cfg

    app.dependency_overrides[get_settings] = lambda: {"mode": "fake"}
    assert TestClient(app).get("/s").json() == {"mode": "fake"}


def test_override_replaces_subdependency_everywhere():
    calls = []

    def leaf():
        calls.append("real")
        return "real"

    def mid(v=Depends(leaf)):
        return f"mid-{v}"

    app = FastAPI()

    @app.get("/x")
    def x(v=Depends(mid)):
        return {"v": v}

    app.dependency_overrides[leaf] = lambda: "fake"
    assert TestClient(app).get("/x").json() == {"v": "mid-fake"}
    assert calls == []  # the real leaf never ran


# ---------- dependency_overrides vs FastScope Inject ----------

class RealSvc:
    def who(self):
        return "real"


class FakeSvc:
    def who(self):
        return "fake"


def make_inject_app():
    box = Container()
    box.add_scoped(RealSvc)
    inject = Inject(RealSvc, box)
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])

    @app.get("/svc")
    def svc(s: Annotated[RealSvc, Depends(inject)]):
        return {"who": s.who()}

    return app, inject


def test_override_the_inject_wrapper_itself_works():
    app, inject = make_inject_app()
    app.dependency_overrides[inject] = lambda: FakeSvc()
    assert TestClient(app).get("/svc").json() == {"who": "fake"}


def test_override_by_service_type_does_not_reach_container():
    # GAP (feeds ticket #12): dependency_overrides is keyed by the callable
    # FastAPI sees. The container resolves RealSvc by type internally, so
    # overriding a FastAPI-level provider for RealSvc changes nothing —
    # users get the real service. Ticket #12 must bridge this.
    app, _ = make_inject_app()

    def fake_provider():
        return FakeSvc()

    app.dependency_overrides[RealSvc] = fake_provider
    assert TestClient(app).get("/svc").json() == {"who": "real"}


# ---------- lifespan ----------

def test_lifespan_runs_only_with_context_manager():
    state = {"started": False}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state["started"] = True
        yield
        state["started"] = False

    app = FastAPI(lifespan=lifespan)

    @app.get("/ping")
    def ping():
        return {"started": state["started"]}

    plain = TestClient(app)  # no context manager -> no lifespan
    assert plain.get("/ping").json() == {"started": False}
    with TestClient(app) as c:
        assert c.get("/ping").json() == {"started": True}
    assert state["started"] is False


class Engine:
    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


def test_singleton_warmed_in_lifespan_closes_at_shutdown():
    # The viable pattern for the current container: produce singletons in
    # a root scope owned by the lifespan, so their cleanup lands on the
    # root stack and runs at shutdown — not at the end of a request.
    box = Container()
    box.add_singleton(Engine)
    holder = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        root = box.new_scope()
        await root.__aenter__()
        holder["engine"] = await root.resolve(Engine)
        app.state.box = box
        yield
        await root.__aexit__(None, None, None)
        # Since #9, singleton cleanup lives on the container stack:
        # shutdown closes the container (container_lifespan does this).
        await box.aclose()

    app = FastAPI(lifespan=lifespan,
                  dependencies=[Depends(scope_dependency(box))])

    @app.get("/engine")
    def engine(e: Annotated[Engine, Depends(Inject(Engine, box))]):
        return {"same": e is holder["engine"], "closed": e.closed}

    with TestClient(app) as c:
        r1 = c.get("/engine").json()
        r2 = c.get("/engine").json()
        assert r1 == r2 == {"same": True, "closed": False}
    assert holder["engine"].closed is True


def test_singleton_first_resolved_in_request_closes_at_container_close():
    # FIXED in #9 (was a pinned gap): singleton cleanup now lives on the
    # container-level stack (contract R2). A singleton first produced
    # inside a request is NOT closed by that request's teardown; it is
    # closed only when the container closes (app lifespan shutdown).
    import asyncio

    box = Container()
    box.add_singleton(Engine)
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    holder = {}

    @app.get("/engine")
    def engine(e: Annotated[Engine, Depends(Inject(Engine, box))]):
        holder["engine"] = e
        return {"closed": e.closed}

    c = TestClient(app)
    assert c.get("/engine").json() == {"closed": False}
    assert holder["engine"].closed is False  # survives request teardown
    assert c.get("/engine").json() == {"closed": False}
    asyncio.run(box.aclose())
    assert holder["engine"].closed is True  # closed at container close
