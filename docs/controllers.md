# Controllers

`@controller` turns a class into an `APIRouter`. The controller itself
is registered as a **scoped service**: on each request it is resolved
from the DI scope — constructor injection included — and the decorated
method is invoked (awaited if it is a coroutine, offloaded to the
threadpool if it is a blocking sync function, exactly like FastAPI's
own handlers).

```python
from typing import Annotated

from fastapi import Query, Security
from fastscope import controller, delete, get, post

@controller(box, "/items", tags=["items"])
class ItemsController:
    def __init__(self, repo: ItemRepository, clock: Clock) -> None:
        self.repo = repo
        self.clock = clock

    @get("", response_model=list[ItemOut])
    def list_items(self,
                   page: Annotated[int, Query(ge=1)] = 1) -> list[dict]:
        """List items."""
        return self.repo.all()

    @post("", response_model=ItemOut, status_code=201)
    def create_item(self, payload: ItemIn) -> dict:
        """Create an item."""
        return self.repo.add(payload.name, payload.price)

    @delete("/{item_id}", status_code=204)
    def remove_item(self, item_id: int) -> None:
        ...

app.include_router(ItemsController.router)
```

## Route decorators

`@get`, `@post`, `@put`, `@patch`, `@delete`, `@head`, `@options`,
`@websocket` and the generic `@route(methods=[...])` accept the same
keyword arguments as `APIRouter` route registration (`response_model`,
`status_code`, `responses`, `deprecated`, …). Routes are registered in
class-body order.

## OpenAPI behaviour

- Method signatures are preserved minus `self`, including `Annotated`
  metadata, defaults and docstrings — validation, parameter models and
  the 422 shape are FastAPI's own.
- Operation ids are explicit and stable: `ItemsController_list_items`
  (class name + method name). Route names stay the method names.
- **Parity is a permanent regression gate**: a controller app and its
  function-based equivalent produce identical OpenAPI documents
  (modulo the operation ids).

## What goes where

- **Constructor parameters** are for class and abstraction services
  resolved by the container. The container never interprets `Depends`
  markers in constructors.
- **Method parameters** are FastAPI's surface: path/query/body
  parameters, `BackgroundTasks`, and function-shaped or per-call
  services via `Inject` (see [Dependency forms](dependencies.md)).
- Auth stays FastAPI's: declare `Security(...)` on method parameters
  as usual; `SecurityScopes` populates inside the security dependency,
  exactly as in function-based apps.
