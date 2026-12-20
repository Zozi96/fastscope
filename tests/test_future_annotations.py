"""Regression tests for ticket #16: this module deliberately uses
``from __future__ import annotations``. Endpoints are defined inside a
factory (closure) and inject with ``Inject(T)`` — no container in the
annotation — which must work under postponed annotations, where an
embedded closure-local container is invisible to FastAPI.
"""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient

from fastscope import Container, Inject, scope_dependency
from fastscope.errors import ResolutionError

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


class Greeter:
    def greet(self) -> str:
        return "hello"


class Stamp:
    """Callable class: its __call__ params stay FastAPI params."""

    def __call__(self, suffix: str = "!") -> str:
        return f"stamp{suffix}"


def build_app() -> tuple[FastAPI, Container]:
    box = Container()
    box.add_scoped(Greeter)
    box.add_transient(Stamp)
    app = FastAPI(dependencies=[Depends(scope_dependency(box))])

    @app.get("/greet")
    def greet(svc: Greeter = Depends(Inject(Greeter))) -> dict:
        return {"msg": svc.greet()}

    @app.get("/stamp")
    def stamp(value: str = Depends(Inject(Stamp))) -> dict:
        return {"value": value}

    @app.websocket("/ws")
    async def ws(
        socket: WebSocket, svc: Greeter = Depends(Inject(Greeter))
    ) -> None:
        await socket.accept()
        await socket.send_text(svc.greet())
        await socket.close()

    return app, box


def test_inject_without_container_under_future_annotations() -> None:
    app, _ = build_app()
    client = TestClient(app)
    assert client.get("/greet").json() == {"msg": "hello"}
    # Callable-class target: its own param is parsed by FastAPI.
    assert client.get("/stamp?suffix=?").json() == {"value": "stamp?"}
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_text() == "hello"


def test_container_mismatch_fails_loudly() -> None:
    app, _ = build_app()
    other = Container()
    other.add_scoped(Greeter)

    @app.get("/wrong")
    def wrong(svc: Greeter = Depends(Inject(Greeter, other))) -> dict:
        return {"msg": svc.greet()}

    client = TestClient(app)
    with pytest.raises(ResolutionError):
        client.get("/wrong")
