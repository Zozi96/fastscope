"""Library tests for ticket #11: every dependency form resolving
inside class controllers, LIFO cleanup, and WebSocket controllers."""

from collections.abc import AsyncIterator, Iterator
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient

from fastscope import (
    Container,
    Inject,
    controller,
    dependency,
    get,
    scope_dependency,
    websocket,
)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

EVENTS: list[str] = []


# -- the fourteen shapes -------------------------------------------------


class PlainSvc:
    def mark(self) -> str:
        return "plain"


class AsyncInitSvc:
    def __init__(self) -> None:
        self.ready = False

    async def __ainit__(self) -> None:
        self.ready = True

    def mark(self) -> str:
        return f"ainit:{self.ready}"


class SyncCallable:
    def __call__(self) -> str:
        return "sync-callable"


class AsyncCallable:
    async def __call__(self) -> str:
        return "async-callable"


class SyncGenCall:
    def __call__(self) -> Iterator[str]:
        EVENTS.append("open:syncgen")
        yield "sync-gen"
        EVENTS.append("close:syncgen")


class AsyncGenCall:
    async def __call__(self) -> AsyncIterator[str]:
        EVENTS.append("open:asyncgen")
        yield "async-gen"
        EVENTS.append("close:asyncgen")


class SyncCM:
    def __enter__(self) -> str:
        EVENTS.append("open:syncCM")
        return "sync-cm"

    def __exit__(self, *exc: object) -> None:
        EVENTS.append("close:syncCM")


class AsyncCM:
    async def __aenter__(self) -> str:
        EVENTS.append("open:asyncCM")
        return "async-cm"

    async def __aexit__(self, *exc: object) -> None:
        EVENTS.append("close:asyncCM")


@dependency(factory="make")
class SyncFactory:
    @classmethod
    def make(cls) -> str:
        return "sync-factory"


@dependency(factory="create")
class AsyncFactory:
    @classmethod
    async def create(cls) -> str:
        return "async-factory"


def sync_fn() -> str:
    return "sync-fn"


async def async_fn() -> str:
    return "async-fn"


def sync_gen_fn() -> Iterator[str]:
    EVENTS.append("open:syncgenfn")
    yield "sync-gen-fn"
    EVENTS.append("close:syncgenfn")


async def async_gen_fn() -> AsyncIterator[str]:
    EVENTS.append("open:asyncgenfn")
    yield "async-gen-fn"
    EVENTS.append("close:asyncgenfn")


def build_box() -> Container:
    box = Container()
    for target in (
        PlainSvc,
        AsyncInitSvc,
        SyncCallable,
        AsyncCallable,
        SyncGenCall,
        AsyncGenCall,
        SyncCM,
        AsyncCM,
        SyncFactory,
        AsyncFactory,
        sync_fn,
        async_fn,
        sync_gen_fn,
        async_gen_fn,
    ):
        box.register(target)
    return box


def test_all_forms_inside_controller() -> None:
    EVENTS.clear()
    box = build_box()

    @controller(box, "/forms")
    class Forms:
        def __init__(
            self,
            plain: PlainSvc,
            ainit: AsyncInitSvc,
            sync_call: SyncCallable,
            async_call: AsyncCallable,
            sync_gen: SyncGenCall,
            async_gen: AsyncGenCall,
            sync_cm: SyncCM,
            async_cm: AsyncCM,
            sync_factory: SyncFactory,
            async_factory: AsyncFactory,
        ) -> None:
            self.values = {
                "plain": plain.mark(),
                "ainit": ainit.mark(),
                "sync_call": sync_call,
                "async_call": async_call,
                "sync_gen": sync_gen,
                "async_gen": async_gen,
                "sync_cm": sync_cm,
                "async_cm": async_cm,
                "sync_factory": sync_factory,
                "async_factory": async_factory,
            }

        @get("")
        def go(
            self,
            sfn: Annotated[str, Depends(Inject(sync_fn, box))],
            afn: Annotated[str, Depends(Inject(async_fn, box))],
            sgf: Annotated[str, Depends(Inject(sync_gen_fn, box))],
            agf: Annotated[str, Depends(Inject(async_gen_fn, box))],
        ) -> dict:
            return {
                **self.values,
                "sfn": sfn,
                "afn": afn,
                "sgf": sgf,
                "agf": agf,
            }

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.include_router(Forms.router)
    r = TestClient(app).get("/forms")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "plain": "plain",
        "ainit": "ainit:True",
        "sync_call": "sync-callable",
        "async_call": "async-callable",
        "sync_gen": "sync-gen",
        "async_gen": "async-gen",
        "sync_cm": "sync-cm",
        "async_cm": "async-cm",
        "sync_factory": "sync-factory",
        "async_factory": "async-factory",
        "sfn": "sync-fn",
        "afn": "async-fn",
        "sgf": "sync-gen-fn",
        "agf": "async-gen-fn",
    }
    # Every opened resource was closed, LIFO across the whole scope:
    # resources opened last (method-level gen fns) close first.
    opens = [e for e in EVENTS if e.startswith("open:")]
    closes = [e for e in EVENTS if e.startswith("close:")]
    assert len(opens) == len(closes) == 6
    assert closes == [
        f"close:{name}" for name in reversed([e[5:] for e in opens])
    ]


def test_websocket_controller_with_scoped_service() -> None:
    box = Container()

    class Greeter:
        def greet(self) -> str:
            return "hello over ws"

    box.add_scoped(Greeter)

    @controller(box, "/chat")
    class Chat:
        def __init__(self, greeter: Greeter) -> None:
            self.greeter = greeter

        @websocket("/ws")
        async def ws(self, socket: WebSocket) -> None:
            await socket.accept()
            await socket.send_text(self.greeter.greet())
            await socket.close()

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.include_router(Chat.router)
    with TestClient(app).websocket_connect("/chat/ws") as s:
        assert s.receive_text() == "hello over ws"


def test_mixed_sync_async_graph_in_controller() -> None:
    box = Container()

    class Repo:
        def data(self) -> str:
            return "repo-data"

    class Service:
        def __init__(self, repo: Repo) -> None:
            self.repo = repo

    box.add_scoped(Repo)
    box.add_scoped(Service)

    @controller(box, "/mix")
    class Mix:
        def __init__(self, svc: Service) -> None:
            self.svc = svc

        @get("")
        async def go(self) -> dict:
            return {"data": self.svc.repo.data()}

    app = FastAPI(dependencies=[Depends(scope_dependency(box))])
    app.include_router(Mix.router)
    assert TestClient(app).get("/mix").json() == {"data": "repo-data"}
