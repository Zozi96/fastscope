import asyncio
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from fastscope.di import (
    Container,
    Inject,
    Kind,
    classify,
    dependency,
    scope_dependency,
)

events: list[str] = []


# ---------- dependency shapes ----------
class Repo:
    def __init__(self):
        self.name = "repo"


class SyncService:  # plain class, constructor injection
    def __init__(self, repo: Repo):
        self.repo = repo


class AsyncInitService:  # plain class + async two-phase init + async cleanup
    def __init__(self, repo: Repo):
        self.repo = repo
        self.ready = False

    async def __ainit__(self):
        self.ready = True
        events.append("ainit")

    async def aclose(self):
        events.append("aclose")


class SyncCallableChecker:  # configured instance-style callable class
    def __init__(self, fixed: str = "hello"):
        self.fixed = fixed

    def __call__(self, q: str = "") -> bool:
        return self.fixed in q


class AsyncDoubler:
    async def __call__(self, x: int = 1) -> int:
        return x * 2


class SyncCMConn:
    def __enter__(self):
        events.append("sync-enter")
        return self

    def __exit__(self, *exc):
        events.append("sync-exit")


class AsyncCMConn:
    async def __aenter__(self):
        events.append("async-enter")
        return self

    async def __aexit__(self, *exc):
        events.append("async-exit")


class SyncGenProvider:
    def __call__(self):
        events.append("gen-setup")
        yield "sync-resource"
        events.append("gen-teardown")


class AsyncGenProvider:
    async def __call__(self):
        events.append("agen-setup")
        yield "async-resource"
        events.append("agen-teardown")


@dependency(factory="create")
class AsyncFactoryProduct:
    def __init__(self, repo: Repo):
        self.repo = repo

    @classmethod
    async def create(cls, repo: Repo):
        events.append("factory")
        return cls(repo)


async def async_func_dep(repo: Repo) -> str:
    return f"async-{repo.name}"


def sync_func_dep(repo: Repo) -> str:
    return f"sync-{repo.name}"


# ---------- classification ----------
def test_classification():
    assert classify(SyncService) is Kind.CLASS_INSTANCE
    assert classify(SyncCallableChecker) is Kind.SYNC_CALLABLE
    assert classify(AsyncDoubler) is Kind.ASYNC_CALLABLE
    assert classify(SyncGenProvider) is Kind.SYNC_GEN_CALL
    assert classify(AsyncGenProvider) is Kind.ASYNC_GEN_CALL
    assert classify(SyncCMConn) is Kind.SYNC_CM
    assert classify(AsyncCMConn) is Kind.ASYNC_CM
    assert classify(AsyncFactoryProduct) is Kind.ASYNC_FACTORY
    assert classify(async_func_dep) is Kind.ASYNC_FUNCTION
    assert classify(sync_func_dep) is Kind.SYNC_FUNCTION


# ---------- resolver, standalone ----------
def run(coro):
    return asyncio.run(coro)


def test_all_shapes_resolve_and_cleanup():
    events.clear()

    async def main():
        c = Container()
        async with c.new_scope() as s:
            svc = await s.resolve(SyncService)
            assert isinstance(svc, SyncService) and isinstance(svc.repo, Repo)
            assert await s.resolve(SyncService) is svc  # scoped identity

            a = await s.resolve(AsyncInitService)
            assert a.ready is True

            assert (
                await s.resolve(SyncCallableChecker, {"q": "say hello world"})
                is True
            )
            # callable shapes are transient by default: result follows the args
            assert await s.resolve(SyncCallableChecker, {"q": "bye"}) is False
            assert await s.resolve(AsyncDoubler, {"x": 21}) == 42

            assert isinstance(await s.resolve(SyncCMConn), SyncCMConn)
            assert isinstance(await s.resolve(AsyncCMConn), AsyncCMConn)
            assert await s.resolve(SyncGenProvider) == "sync-resource"
            assert await s.resolve(AsyncGenProvider) == "async-resource"

            prod = await s.resolve(AsyncFactoryProduct)
            assert isinstance(prod, AsyncFactoryProduct) and isinstance(
                prod.repo, Repo
            )

            assert await s.resolve(async_func_dep) == "async-repo"
            assert await s.resolve(sync_func_dep) == "sync-repo"
        return svc

    run(main())
    # everything with setup/teardown closed, LIFO-ish, after scope exit
    for e in (
        "aclose",
        "sync-exit",
        "async-exit",
        "gen-teardown",
        "agen-teardown",
    ):
        assert e in events, events
    assert (
        events.index("agen-teardown")
        < events.index("gen-teardown")
        < events.index("aclose")
    )


def test_new_scope_new_instances():
    async def main():
        c = Container()
        async with c.new_scope() as s1:
            a = await s1.resolve(SyncService)
        async with c.new_scope() as s2:
            b = await s2.resolve(SyncService)
        assert a is not b

    run(main())


# ---------- FastAPI integration ----------
def make_app():
    c = Container()
    app = FastAPI(dependencies=[Depends(scope_dependency(c))])

    @app.get("/sync-service")
    def sync_service(
        svc: Annotated[SyncService, Depends(Inject(SyncService, c))],
    ):
        return {"repo": svc.repo.name}

    @app.get("/async-init")
    def async_init(
        svc: Annotated[AsyncInitService, Depends(Inject(AsyncInitService, c))],
    ):
        return {"ready": svc.ready}

    @app.get("/async-cm")
    def async_cm(
        conn: Annotated[AsyncCMConn, Depends(Inject(AsyncCMConn, c))],
    ):
        return {"ok": isinstance(conn, AsyncCMConn)}

    @app.get("/sync-cm")
    def sync_cm(conn: Annotated[SyncCMConn, Depends(Inject(SyncCMConn, c))]):
        return {"ok": isinstance(conn, SyncCMConn)}

    @app.get("/checker")
    def checker(ok: Annotated[bool, Depends(Inject(SyncCallableChecker, c))]):
        return {"ok": ok}

    return app


def test_fastapi_integration():
    events.clear()
    client = TestClient(make_app())
    assert client.get("/sync-service").json() == {"repo": "repo"}
    assert client.get("/async-init").json() == {"ready": True}
    assert "aclose" in events  # scope closed after the request
    assert client.get("/async-cm").json() == {"ok": True}
    assert client.get("/sync-cm").json() == {"ok": True}
    # __call__ signature (q) is exposed to FastAPI by the Inject wrapper
    assert client.get("/checker", params={"q": "well hello there"}).json() == {
        "ok": True
    }
    assert client.get("/checker", params={"q": "nope"}).json() == {"ok": False}
    r = client.get("/openapi.json")
    assert "q" in str(r.json()["paths"]["/checker"])
