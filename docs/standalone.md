# Standalone use (no FastAPI)

The dependency-injection core — `Container` and `Scope` — is not
tied to FastAPI. Only the bridge (`scope_dependency`, `Inject`) and
the controllers are. Any class graph you can resolve in a request can
be resolved in a **job, CLI, worker, script or test**, with the same
lifetimes, abstraction registrations, captive/circular checks and
LIFO cleanup.

```python
import asyncio

from fastscope import Container

box = Container()
box.add_singleton(AuditLog)
box.add_scoped(DbSession)       # async context manager
box.add_scoped(Repository)
box.add_scoped(ReportService)   # service -> repository -> session


async def main() -> None:
    async with box.new_scope() as scope:   # a scope you open yourself
        service = await scope.resolve(ReportService)
        service.run()
    # scoped services are closed here, LIFO, exactly as at the
    # end of an HTTP request
    await box.aclose()                     # singletons close here

asyncio.run(main())
```

## The mapping

| FastAPI world | Standalone world |
|---|---|
| One scope per HTTP request / WebSocket connection | One scope per unit of work (one job run, one message, one command) |
| `Depends(scope_dependency(box))` opens the scope | `async with box.new_scope() as scope` |
| Controllers and `Inject` resolve from the scope | `await scope.resolve(T)` |
| `container_lifespan` closes the container at shutdown | `await box.aclose()` when the process/job ends |

## Rules that still apply

- Scoped services are shared *within* the scope you opened and
  isolated from the next one — open one scope per unit of work, not
  one per process (unless the work really is process-wide).
- Singletons are owned by the container and closed by `aclose()`,
  never by a scope.
- Captive dependencies (singleton → scoped, transitively) and
  circular graphs are errors, exactly as in the web wiring.
- Constructor injection works with postponed annotations
  (`from __future__ import annotations`) and forward references: the
  resolver evaluates hints with `typing.get_type_hints`. Names that
  exist only inside a closure cannot be resolved that way — define
  service classes at module level, as you would for pickling.
- Sync producers still run in a threadpool, never on the event loop.

FastAPI remains a package dependency of FastScope, but no `FastAPI`
app, route or `TestClient` is involved in this mode — the standalone
suite (`tests/test_standalone.py`) never imports it.
