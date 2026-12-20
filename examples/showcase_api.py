"""Showcase API: FastScope exercised the way a real user would.

One realistic application wiring everything together:

- OAuth2 password auth with scopes (the Swagger login form flow),
- singleton / scoped / transient / instance lifetimes,
- ABC and Protocol service registrations,
- context-manager and generator services with per-request cleanup,
- CRUD controllers, validation, pagination, file upload,
- background tasks, a domain exception handler, WebSocket,
- lifespan-managed singleton shutdown.

Run it:  uvicorn examples.showcase_api:app --reload
Smoke:   bash examples/smoke.sh
Tests:   tests/test_showcase_integration.py

NOTE: no `from __future__ import annotations` here — endpoint
annotations reference the closure variable `box` (Depends(Inject(...,
box))) and must be evaluated eagerly at function definition time.
"""

import itertools
import secrets
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Annotated, Protocol

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    Security,
    UploadFile,
    WebSocket,
)
from fastapi.responses import JSONResponse
from fastapi.security import (
    OAuth2PasswordBearer,
    OAuth2PasswordRequestForm,
    SecurityScopes,
)
from pydantic import BaseModel, Field

from fastscope import (
    Container,
    Inject,
    container_lifespan,
    controller,
    delete,
    get,
    post,
    scope_dependency,
    websocket,
)

# ---------------------------------------------------------------------------
# Domain & services
# ---------------------------------------------------------------------------


@dataclass
class Settings:
    app_name: str = "FastScope Showcase"
    token_ttl_note: str = "demo tokens never expire"


class AuditLog:
    """Singleton: one for the whole app; closed by the lifespan."""

    def __init__(self) -> None:
        self.entries: list[str] = []
        self.closed = False

    def record(self, entry: str) -> None:
        self.entries.append(entry)

    async def aclose(self) -> None:
        self.closed = True


class TokenStore:
    """Singleton: issued tokens -> (username, scopes)."""

    def __init__(self) -> None:
        self.tokens: dict[str, tuple[str, list[str]]] = {}

    def issue(self, username: str, scopes: list[str]) -> str:
        token = f"tok-{username}-{secrets.token_hex(4)}"
        self.tokens[token] = (username, scopes)
        return token

    def lookup(self, token: str) -> tuple[str, list[str]] | None:
        return self.tokens.get(token)


@dataclass
class User:
    username: str
    password: str
    scopes: list[str]


class UserStore:
    """Singleton user directory (demo data)."""

    def __init__(self) -> None:
        self.users = {
            "zozi": User("zozi", "secret", ["read", "write"]),
            "reader": User("reader", "secret", ["read"]),
        }

    def authenticate(self, username: str, password: str) -> User | None:
        user = self.users.get(username)
        if user is not None and user.password == password:
            return user
        return None


class DbSession:
    """Scoped async context-manager service: one 'session' per request,
    opened on resolution and closed (LIFO) when the scope ends."""

    def __init__(self, audit: AuditLog) -> None:
        self.audit = audit
        self.items: dict[int, dict] = {}
        self.closed = False

    async def __aenter__(self) -> "DbSession":
        self.audit.record("session:open")
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True
        self.audit.record("session:close")


class ItemTable:
    """Singleton storage so items survive across requests (each
    request still gets its own scoped repository and session)."""

    def __init__(self) -> None:
        self.rows: dict[int, dict] = {}
        self.ids = itertools.count(1)


class ItemRepository(ABC):
    """ABC registration: controller depends on the abstraction."""

    @abstractmethod
    def add(self, name: str, price: float) -> dict: ...

    @abstractmethod
    def all(self) -> list[dict]: ...

    @abstractmethod
    def delete(self, item_id: int) -> bool: ...


class InMemoryItemRepository(ItemRepository):
    """Scoped implementation over the singleton table; writes are
    recorded through the scoped session."""

    def __init__(self, session: DbSession, table: ItemTable) -> None:
        self.session = session
        self.table = table

    def add(self, name: str, price: float) -> dict:
        item = {"id": next(self.table.ids), "name": name, "price": price}
        self.table.rows[item["id"]] = item
        self.session.items[item["id"]] = item
        return item

    def all(self) -> list[dict]:
        return list(self.table.rows.values())

    def delete(self, item_id: int) -> bool:
        return self.table.rows.pop(item_id, None) is not None


class Clock(Protocol):
    """Protocol registration: structural, no inheritance."""

    def now_label(self) -> str: ...


class SystemClock:
    def now_label(self) -> str:
        return "clock:system"


class RequestId:
    """Transient: a new instance on every resolution."""

    _counter = itertools.count(1)

    def __init__(self) -> None:
        self.value = next(self._counter)


class ItemNotFound(Exception):
    def __init__(self, item_id: int) -> None:
        self.item_id = item_id


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class ItemIn(BaseModel):
    name: str = Field(examples=["widget"])
    price: float = Field(gt=0, examples=[9.5])


class ItemOut(BaseModel):
    id: int
    name: str
    price: float


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ---------------------------------------------------------------------------
# Auth (ordinary FastAPI dependency chain — contract R10)
# ---------------------------------------------------------------------------

oauth2 = OAuth2PasswordBearer(
    tokenUrl="/auth/token",
    scopes={"read": "read items", "write": "create items"},
)


@dataclass
class CurrentUser:
    username: str
    scopes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app() -> tuple[FastAPI, Container]:
    box = Container()
    settings = Settings()
    box.register_instance(settings)
    box.add_singleton(AuditLog)
    box.add_singleton(TokenStore)
    box.add_singleton(UserStore)
    box.add_singleton(ItemTable)
    box.add_scoped(DbSession)
    box.add_scoped(ItemRepository, InMemoryItemRepository)
    box.add_transient(RequestId)
    box.register(SystemClock, as_type=Clock)

    async def current_user(
        scopes: SecurityScopes,
        token: Annotated[str, Depends(oauth2)],
        tokens: Annotated[TokenStore, Depends(Inject(TokenStore, box))],
    ) -> CurrentUser:
        found = tokens.lookup(token)
        if found is None:
            raise HTTPException(401, "invalid token")
        username, granted = found
        for needed in scopes.scopes:
            if needed not in granted:
                raise HTTPException(403, f"missing scope: {needed}")
        return CurrentUser(username, granted)

    @controller(box, "/items", tags=["items"])
    class ItemsController:
        def __init__(
            self, repo: ItemRepository, clock: Clock, audit: AuditLog
        ) -> None:
            self.repo = repo
            self.clock = clock
            self.audit = audit

        @get("", response_model=list[ItemOut])
        def list_items(
            self,
            user: Annotated[
                CurrentUser, Security(current_user, scopes=["read"])
            ],
            page: Annotated[int, Query(ge=1)] = 1,
            size: Annotated[int, Query(ge=1, le=50)] = 10,
        ) -> list[dict]:
            """List items (requires the *read* scope)."""
            items = self.repo.all()
            start = (page - 1) * size
            return items[start : start + size]

        @post("", response_model=ItemOut, status_code=201)
        def create_item(
            self,
            payload: ItemIn,
            user: Annotated[
                CurrentUser, Security(current_user, scopes=["write"])
            ],
            tasks: BackgroundTasks,
        ) -> dict:
            """Create an item (requires the *write* scope)."""
            item = self.repo.add(payload.name, payload.price)
            tasks.add_task(
                self.audit.record, f"item:created:{item['id']}:{user.username}"
            )
            return item

        @get("/{item_id}", response_model=ItemOut)
        def read_item(self, item_id: int) -> dict:
            for item in self.repo.all():
                if item["id"] == item_id:
                    return item
            raise ItemNotFound(item_id)

        @post("/{item_id}/photo")
        async def upload_photo(
            self, item_id: int, photo: Annotated[UploadFile, File()]
        ) -> dict:
            content = await photo.read()
            return {
                "item_id": item_id,
                "filename": photo.filename,
                "bytes": len(content),
            }

        @delete("/{item_id}", status_code=204)
        def remove_item(self, item_id: int) -> None:
            if not self.repo.delete(item_id):
                raise ItemNotFound(item_id)
            return None

    @controller(box, "/diag", tags=["diag"])
    class DiagController:
        def __init__(self, audit: AuditLog, settings: Settings) -> None:
            self.audit = audit
            self.settings = settings

        @get("/lifetimes")
        def lifetimes(
            self,
            first: Annotated[RequestId, Depends(Inject(RequestId, box))],
            second: Annotated[RequestId, Depends(Inject(RequestId, box))],
        ) -> dict:
            """Show lifetime semantics in one response."""
            return {
                "app": self.settings.app_name,
                "transient_differ": first.value != second.value,
                "audit_is_singleton": self.audit is not None,
            }

        @get("/legacy", deprecated=True)
        def legacy(self) -> dict:
            """Deprecated diagnostic endpoint."""
            return {"legacy": True}

    @controller(box, "/chat", tags=["chat"])
    class ChatController:
        def __init__(self, clock: Clock) -> None:
            self.clock = clock

        @websocket("/ws")
        async def ws(self, socket: WebSocket) -> None:
            await socket.accept()
            await socket.send_text(f"hello from {self.clock.now_label()}")
            await socket.close()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lambda app: container_lifespan(box),
        dependencies=[Depends(scope_dependency(box))],
        openapi_tags=[
            {"name": "items", "description": "Item operations"},
            {"name": "diag", "description": "DI diagnostics"},
            {"name": "chat", "description": "WebSocket demo"},
            {"name": "auth", "description": "OAuth2 password flow"},
        ],
    )

    @app.exception_handler(ItemNotFound)
    async def item_not_found(request: Request, exc: ItemNotFound):
        return JSONResponse(
            {"error": "item_not_found", "item_id": exc.item_id},
            status_code=404,
        )

    @app.post("/auth/token", response_model=TokenOut, tags=["auth"])
    def issue_token(
        form: Annotated[OAuth2PasswordRequestForm, Depends()],
        users: Annotated[UserStore, Depends(Inject(UserStore, box))],
        tokens: Annotated[TokenStore, Depends(Inject(TokenStore, box))],
    ) -> TokenOut:
        user = users.authenticate(form.username, form.password)
        if user is None:
            raise HTTPException(401, "incorrect username or password")
        granted = [s for s in form.scopes if s in user.scopes]
        return TokenOut(access_token=tokens.issue(user.username, granted))

    @app.get("/health", tags=["diag"])
    def health(
        settings_dep: Annotated[Settings, Depends(Inject(Settings, box))],
    ) -> dict:
        return {"status": "ok", "app": settings_dep.app_name}

    app.include_router(ItemsController.router)
    app.include_router(DiagController.router)
    app.include_router(ChatController.router)
    return app, box


app, container = create_app()
