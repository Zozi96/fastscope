<p align="center">
  <img src="assets/logo.png" alt="FastScope logo" width="320">
</p>

# FastScope

Class-based controllers and ASP.NET Core / NestJS-style dependency
injection for [FastAPI](https://fastapi.tiangolo.com). Pure Python.

```python
from typing import Annotated

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from fastscope import Container, controller, get, post, scope_dependency


class GreetingService:
    def greet(self, name: str) -> str:
        return f"Hello, {name}!"


class MessageOut(BaseModel):
    message: str


box = Container()
box.add_scoped(GreetingService)


@controller(box, "/greetings", tags=["greetings"])
class GreetingsController:
    def __init__(self, service: GreetingService) -> None:
        self.service = service

    @get("/{name}", response_model=MessageOut)
    def greet(self, name: str) -> MessageOut:
        return MessageOut(message=self.service.greet(name))

    @post("/shout/{name}", response_model=MessageOut)
    def shout(self, name: str) -> MessageOut:
        return MessageOut(message=self.service.greet(name).upper())


app = FastAPI(dependencies=[Depends(scope_dependency(box))])
app.include_router(GreetingsController.router)
```

(The snippet above is executed by the test suite, verbatim.)

## What it provides

- **Controllers as classes** — `@controller` turns a class into an
  `APIRouter`; verb decorators (`@get`, `@post`, `@put`, `@patch`,
  `@delete`, `@websocket`, …) mark the handlers. Constructor parameters
  are injected per request from the DI scope. OpenAPI output is
  identical to the function-based equivalent (a permanent regression
  test proves it).
- **A real container** — `add_singleton` / `add_scoped` /
  `add_transient` / `register_instance`, registration by abstraction
  (ABC nominal, `typing.Protocol` structural), captive-dependency
  detection (singleton → scoped is an error), and cycle detection.
- **Every dependency shape** — plain classes, async two-phase init
  (`__ainit__`), sync/async callables, sync/async generator callables,
  sync/async context managers, sync/async factory classmethods, and
  plain functions — all resolved by one async-first resolver with LIFO
  cleanup per scope.
- **Standalone core** — the container also resolves class graphs
  with no FastAPI app at all (`container.new_scope()` +
  `scope.resolve(T)`), for jobs, CLIs, workers and tests, with the
  same lifetimes and cleanup. See the docs' "Standalone use" page.
- **FastAPI-native integration** — one scope per HTTP request *or*
  WebSocket connection (a single `HTTPConnection` bridge serves both),
  sync production offloaded to a threadpool like FastAPI itself,
  `dependency_overrides` honoured by service type, and the Swagger
  OAuth2 login form working end-to-end. The full evidence matrix is in
  [COMPAT.md](COMPAT.md).

## Why not a Rust core?

A PyO3 compiled-plan resolver (pydantic-style) was benchmarked against
pure Python and rejected on measurement: 1.35–1.63×, below the 3× bar
set for it — dependency resolution is orchestration of Python
callables, not computation over data.

## Install

```bash
pip install fastscope            # not yet on PyPI — install from source
pip install -e ".[dev]"          # development
```

Optional extras follow FastAPI's own pattern: `fastscope[forms]`
(python-multipart), `fastscope[sessions]` (itsdangerous).

## Development

```bash
pytest                    # library tests + compatibility spikes
ruff check src tests      # PEP 8 / import order
ruff format src tests
mypy                      # typed public API (py.typed)
```

Work is tracked as tracer-bullet issues in this repository: the
compatibility spikes (#2–#7, #14) and the integration contract in
COMPAT.md (#8) preceded the implementation (#9–#13).

## License

MIT

## Showcase & integration tests

`examples/showcase_api.py` is a complete demo API — OAuth2 password
auth with scopes (the Swagger login flow), singleton/scoped/transient
lifetimes, ABC + Protocol registrations, CRUD controllers, file
upload, background tasks, WebSocket and lifespan-managed shutdown.
Its integration suite (`tests/test_showcase_integration.py`) drives
the whole surface end-to-end, and `bash examples/smoke.sh` boots it
on a real uvicorn server for a live smoke check.
