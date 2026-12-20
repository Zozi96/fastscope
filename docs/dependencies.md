# Dependency forms

FastScope's resolver is async-first and classifies each registration
once, at registration time. Every shape below is verified by the test
suite, including inside controllers.

## Class shapes

| Shape | How it is produced | Cleanup |
|---|---|---|
| Plain class | Constructor injection from `__init__` annotations | `aclose()` / `close()` if defined |
| Class + `async __ainit__` | Constructed, then awaited two-phase init | Same |
| Sync / async callable class (`__call__`) | Instance is constructed; resolving returns the *result* of calling it | — |
| Sync / async generator callable | The generator is entered per resolution | Generator closed by the scope |
| Sync / async context manager (`__enter__` / `__aenter__`) | Entered per resolution | Exited (LIFO) at scope end |
| Factory class | `@dependency(factory="create")` — a sync or async classmethod builds the instance | Same as plain class |

## Function shapes

Plain functions, async functions, and sync/async generator functions
can be registered as transient producers:

```python
def make_request_id() -> RequestId: ...
box.register(make_request_id)  # keyed by the function itself;
                               # resolving it returns the produced value
```

Sync producers (functions, constructors, generator/context-manager
entry) run in FastAPI's threadpool, never on the event loop — the same
rule FastAPI applies to its own sync dependencies.

## Inject: resolving from endpoint parameters

`Inject` builds a `Depends`-compatible callable for parameters that
are not constructor-injected — typically in plain function endpoints,
or for function-shaped dependencies in controller methods:

```python
from typing import Annotated
from fastapi import Depends
from fastscope import Inject

@app.get("/health")
def health(settings: Annotated[Settings, Depends(Inject(Settings))]):
    ...
```

The container argument is optional. `Inject(T)` resolves through the
scope already open on the connection; pass the container
(`Inject(T, box)`) only when you need to pin a specific one — and note
that the explicit form must be *eagerly evaluated*: in a module using
`from __future__ import annotations`, an annotation embedding a
closure-local container cannot be resolved by FastAPI (postponed
annotations resolve against module globals) and the parameter
silently degrades into a query field. The containerless form has no
such restriction. If an explicitly passed container does not own the
open scope, resolution raises `ResolutionError` instead of resolving
from the wrong container.

For callable classes and functions, the generated wrapper carries the
target's own parameters (minus `self`), so FastAPI parses and
documents them exactly as with a plain function dependency. Service
constructors, by contrast, are **never** exposed as API parameters.

## The scope bridge

One scope per HTTP request or WebSocket connection:

```python
app = FastAPI(dependencies=[Depends(scope_dependency(box))])
```

A single private `HTTPConnection` parameter serves both transports —
FastAPI injects a `Request` on HTTP routes and a `WebSocket` on
WebSocket routes. On WebSocket routes the scope lives for the whole
connection and closes on disconnect; exceptions (including
`WebSocketDisconnect`) propagate into the scope's cleanup, never
swallowed. Scoped services therefore live for the whole WebSocket
connection, and `Body` parameters do not exist there — both are
FastAPI's own semantics.

!!! warning "Background tasks"
    FastAPI runs background tasks *after* the scope has been torn
    down. Never pass scoped services into a background task; capture
    plain values (or a singleton) instead.
