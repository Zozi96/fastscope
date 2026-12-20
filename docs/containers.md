# Containers & lifetimes

A `Container` is the registry (the `IServiceCollection` of ASP.NET
Core). Services are registered once, at startup, and resolved per
request through a `Scope`.

```python
from fastscope import Container

box = Container()
box.add_singleton(AuditLog)          # one instance for the app
box.add_scoped(DbSession)            # one instance per request
box.add_transient(RequestId)         # a new instance per resolution
box.register_instance(settings)      # an existing object, as-is
```

## Lifetimes

| Registration | Semantics | Cleanup |
|---|---|---|
| `add_singleton(T)` / `add_singleton(A, Impl)` | Created lazily on first resolution, shared by every scope | Closed when the container closes (see lifespan below) |
| `add_scoped(T)` | One instance per scope (per HTTP request or WebSocket connection) | Closed, LIFO, when the scope ends — after the response body for streaming responses |
| `add_transient(T)` | A new instance on every resolution | Cleaned up by the scope that produced it |
| `register_instance(obj)` | The exact object, keyed by its type | Closed once when the container closes, if it defines a cleanup protocol |

Defaults when a service is registered without an explicit lifetime
follow the same rule .NET applies: instances and context managers are
scoped; callables, factories and functions are transient (caching
their return values by type would serve stale results).

## Registration by abstraction

Register an implementation under the abstraction your consumers
depend on:

```python
from abc import ABC, abstractmethod
from typing import Protocol

class ItemRepository(ABC):
    @abstractmethod
    def all(self) -> list[dict]: ...

class InMemoryItemRepository(ItemRepository):
    ...

box.add_scoped(ItemRepository, InMemoryItemRepository)

class Clock(Protocol):
    def now_label(self) -> str: ...

class SystemClock:  # no inheritance — structural match
    def now_label(self) -> str: ...

box.register(SystemClock, as_type=Clock)
```

- **ABC** registrations are validated nominally at registration time
  (`issubclass`); an abstract class cannot be its own implementation.
- **Protocol** registrations are validated structurally at
  registration time (required members must exist). Prefer Protocol by
  default; use ABC when you need shared code or runtime enforcement.

## Rules the container enforces

- **Captive dependencies are errors.** A singleton that transitively
  depends on a scoped service raises `CaptiveDependencyError` — the
  scoped instance would otherwise be captured for the app's lifetime
  (the equivalent of .NET's `ValidateScopes`).
- **Cycles are errors.** Circular constructor graphs raise
  `CircularDependencyError` instead of recursing forever.
- **Singletons are owned by the container**, never by a request: a
  singleton first resolved inside a request is *not* closed when that
  request ends. Wire the lifespan so the container closes at shutdown:

```python
from fastapi import FastAPI
from fastscope import container_lifespan

app = FastAPI(lifespan=lambda app: container_lifespan(box))
```

## Overrides for tests

Two mechanisms, mirroring what tests actually do:

```python
# FastAPI's own mapping, keyed by service type — honoured by Inject
app.dependency_overrides[ItemRepository] = FakeRepository()

# Container-level, context-managed — also covers controller constructors
with box.override(ItemRepository, FakeRepository()):
    ...
box.clear_overrides()
```

Overrides whose callables declare their own FastAPI parameters cannot
be applied by the type bridge; use a container override for those.
Each test should use a fresh `Container` when it needs isolated
singletons.
