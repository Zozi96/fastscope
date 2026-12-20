"""Spike #3 — FastAPI dependency engine internals FastScope must respect.

Findings: spikes/fastapi-compat/03-dependency-engine.md
"""
import threading

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.security import OAuth2PasswordBearer
from fastapi.testclient import TestClient

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# ---------- cache semantics ----------

def test_dependency_cached_per_request():
    calls = {"n": 0}

    def dep():
        calls["n"] += 1
        return calls["n"]

    def sub(v=Depends(dep)):
        return v

    app = FastAPI()

    @app.get("/x")
    def x(a=Depends(dep), b=Depends(sub)):
        return {"a": a, "b": b}

    r = TestClient(app).get("/x")
    assert r.json() == {"a": 1, "b": 1}  # same cached instance/value
    assert calls["n"] == 1


def test_use_cache_false_reexecutes():
    calls = {"n": 0}

    def dep():
        calls["n"] += 1
        return calls["n"]

    app = FastAPI()

    @app.get("/x")
    def x(a=Depends(dep), b=Depends(dep, use_cache=False)):
        return {"a": a, "b": b}

    r = TestClient(app).get("/x")
    assert r.json() == {"a": 1, "b": 2}
    assert calls["n"] == 2


def test_cache_not_shared_across_requests():
    calls = {"n": 0}

    def dep():
        calls["n"] += 1
        return calls["n"]

    app = FastAPI()

    @app.get("/x")
    def x(v=Depends(dep)):
        return {"v": v}

    c = TestClient(app)
    assert c.get("/x").json() == {"v": 1}
    assert c.get("/x").json() == {"v": 2}


# ---------- yield dependencies & scopes ----------

def test_yield_dep_open_during_handler_closed_after():
    events = []

    def dep():
        events.append("open")
        yield "v"
        events.append("close")

    app = FastAPI()

    @app.get("/x")
    def x(v=Depends(dep)):
        events.append("handler")
        return {"v": v}

    TestClient(app).get("/x")
    assert events == ["open", "handler", "close"]


def test_yield_scopes_close_after_streaming_both_scopes():
    # FINDING (FastAPI 0.168.3): despite the docs' function-vs-request
    # scope distinction, BOTH exit stacks stay open for the whole response
    # including body streaming, and the function-scope stack closes LAST:
    #   fn-open, req-open, stream-start, stream-end, req-close, fn-close
    # So in practice the two scopes do NOT differ in teardown timing for
    # streaming responses on this version — FastScope scoped cleanup tied
    # to its own request exit stack inherits the same "after the body"
    # semantics, which is the safe behaviour for DB sessions etc.
    events = []

    async def dep_fn():
        events.append("fn-open")
        yield
        events.append("fn-close")

    async def dep_req():
        events.append("req-open")
        yield
        events.append("req-close")

    app = FastAPI()

    async def gen():
        events.append("stream-start")
        yield b"chunk"
        events.append("stream-end")

    @app.get("/s")
    def s(a=Depends(dep_fn), b=Depends(dep_req, scope="request")):
        return StreamingResponse(gen())

    with TestClient(app) as c:
        r = c.get("/s")
        assert r.content == b"chunk"
    assert events.index("fn-close") > events.index("stream-end")
    assert events.index("req-close") > events.index("stream-end")
    assert events.index("fn-close") > events.index("req-close")


def test_yield_dep_exception_propagates_to_dep():
    seen = []

    def dep():
        try:
            yield "v"
        except ValueError:
            seen.append("dep-saw-error")
            raise

    app = FastAPI()

    @app.get("/boom")
    def boom(v=Depends(dep)):
        raise ValueError("nope")

    with pytest.raises(ValueError):
        TestClient(app, raise_server_exceptions=True).get("/boom")
    assert seen == ["dep-saw-error"]


# ---------- execution model ----------

def test_sync_dependency_runs_in_threadpool():
    ids = {}

    def sync_dep():
        ids["dep"] = threading.get_ident()

    async def handler(v=Depends(sync_dep)):
        ids["handler"] = threading.get_ident()
        return {}

    app = FastAPI()
    app.get("/x")(handler)
    TestClient(app).get("/x")
    assert ids["dep"] != ids["handler"]  # sync dep offloaded to threadpool


def test_sync_handler_also_threadpool():
    ids = {}

    def handler():
        ids["handler"] = threading.get_ident()
        return {}

    async def probe():
        ids["loop"] = threading.get_ident()
        return {}

    app = FastAPI()
    app.get("/sync")(handler)
    app.get("/probe")(probe)
    c = TestClient(app)
    c.get("/probe")
    c.get("/sync")
    assert ids["handler"] != ids["loop"]


# ---------- dependency forms ----------

class Settings:
    def __init__(self, prefix: str = "p"):
        self.prefix = prefix


def test_class_dependency_uses_init_signature():
    app = FastAPI()

    @app.get("/x")
    def x(s: Settings = Depends()):
        return {"prefix": s.prefix}

    assert TestClient(app).get("/x?prefix=zz").json() == {"prefix": "zz"}


def test_callable_instance_dependency():
    class Checker:
        def __init__(self, allowed: str):
            self.allowed = allowed

        def __call__(self, q: str = "none"):
            return q == self.allowed

    app = FastAPI()

    @app.get("/x")
    def x(ok=Depends(Checker("yes"))):
        return {"ok": ok}

    c = TestClient(app)
    assert c.get("/x?q=yes").json() == {"ok": True}
    assert c.get("/x?q=no").json() == {"ok": False}


def test_security_dependency_is_a_normal_dependency():
    oauth = OAuth2PasswordBearer(tokenUrl="/token")
    app = FastAPI()

    @app.get("/me")
    def me(token: str = Depends(oauth)):
        return {"token": token}

    c = TestClient(app)
    assert c.get("/me").status_code == 401
    assert c.get("/me", headers={"Authorization": "Bearer abc"}).json() == {"token": "abc"}


def test_subdependency_chain_depth_and_request_access():
    def leaf(request: Request):
        return request.headers.get("x-tag", "absent")

    def mid(v=Depends(leaf)):
        return f"mid:{v}"

    app = FastAPI()

    @app.get("/x")
    def x(v=Depends(mid)):
        return {"v": v}

    assert TestClient(app).get("/x", headers={"x-tag": "T"}).json() == {"v": "mid:T"}
