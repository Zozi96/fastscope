"""FastAPI bridge: scope wiring, the ``Inject`` dependency factory and
the container lifespan helper.

One bridge serves both transports (contract rule R9): the generated
callables take a single ``HTTPConnection``-typed parameter, which
FastAPI injects as a ``Request`` on HTTP routes and as a ``WebSocket``
on WebSocket routes. The parameter is private and keyword-only so it
can never collide with a user parameter or appear in OpenAPI.
"""

from __future__ import annotations

import inspect
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Request
from starlette.requests import HTTPConnection

from fastscope.classification import (
    Kind,
    call_params,
    classify,
    resolved_params,
)
from fastscope.container import Container
from fastscope.errors import ResolutionError, ScopeNotOpenError
from fastscope.scope import Scope

CONN_PARAM = "_fastscope_conn"
_STATE_KEY = "di_scope"


def get_scope(conn: HTTPConnection) -> Scope:
    """Return the DI scope stored on this connection, or raise a
    descriptive error when the wiring is missing."""
    scope = getattr(conn.state, _STATE_KEY, None)
    if scope is None:
        raise ScopeNotOpenError(
            "FastScope scope is not open for this request/connection: "
            "add Depends(scope_dependency(container)) to the app or "
            "router dependencies"
        )
    return scope


def scope_dependency(container: Container) -> Any:
    """App/router-level yield dependency: opens one DI scope per HTTP
    request or WebSocket connection and stores it on the connection
    state. The callable is memoized on the container so FastAPI's
    dependency cache (and ``dependency_overrides``) see one identity.
    """
    if container._scope_dependency is not None:
        return container._scope_dependency

    async def _scope(_fastscope_conn: HTTPConnection) -> AsyncIterator[Scope]:
        async with container.new_scope() as scope:
            setattr(_fastscope_conn.state, _STATE_KEY, scope)
            yield scope

    container._scope_dependency = _scope
    return _scope


@asynccontextmanager
async def container_lifespan(container: Container) -> AsyncIterator[None]:
    """Lifespan helper: closes the container (singletons, registered
    instances) at app shutdown.

    Usage::

        app = FastAPI(lifespan=lambda app: container_lifespan(box))
    """
    try:
        yield
    finally:
        await container.aclose()


def _extra_params(target: Any, container: Container | None) -> list:
    if container is not None:
        # Read the compiled spec: its fastapi_params come from the
        # *implementation* behind the key (the pre-#19 code branched
        # on the requested key and computed call params from the
        # abstraction itself).
        return list(container.spec_of(target).fastapi_params)
    kind = classify(target)
    if kind in (
        Kind.SYNC_CALLABLE,
        Kind.ASYNC_CALLABLE,
        Kind.SYNC_GEN_CALL,
        Kind.ASYNC_GEN_CALL,
    ):
        return call_params(target)
    if kind in (
        Kind.SYNC_FUNCTION,
        Kind.ASYNC_FUNCTION,
        Kind.SYNC_GEN_FUNCTION,
        Kind.ASYNC_GEN_FUNCTION,
    ):
        return resolved_params(target, target, drop_first=False)
    return []


def Inject(target: Any, container: Container | None = None) -> Any:
    """Build a ``Depends``-compatible callable resolving ``target``
    from the current scope.

    For callable classes and functions, the generated wrapper carries
    the target's own parameters (minus ``self``), so FastAPI still
    parses and documents them (query, headers, sub-``Depends``) exactly
    as with a plain function dependency.

    ``container`` may be omitted: the wrapper then resolves through
    whichever scope is open on the connection. Prefer the omitted form
    in modules using ``from __future__ import annotations`` — the
    annotation then references only module-level names, while an
    embedded closure-local container cannot be resolved by FastAPI
    from a postponed annotation (see COMPAT.md, ticket #16). When a
    container is given and the open scope belongs to a different one,
    resolution fails loudly instead of resolving from the wrong
    container.
    """
    extra = _extra_params(target, container)
    for param in extra:
        if param.annotation is Request:
            warnings.warn(
                f"{target!r} declares a Request-typed parameter "
                f"'{param.name}': it will not be injectable on "
                "WebSocket routes; use HTTPConnection instead",
                UserWarning,
                stacklevel=2,
            )

    annotations: dict[str, Any] = {CONN_PARAM: HTTPConnection}
    for param in extra:
        if param.annotation is not inspect.Parameter.empty:
            annotations[param.name] = param.annotation

    async def _wrapper(**kwargs: Any) -> Any:
        conn: HTTPConnection = kwargs.pop(CONN_PARAM)
        scope = get_scope(conn)
        if container is not None and scope.container is not container:
            raise ResolutionError(
                f"Inject({getattr(target, '__name__', target)}) was "
                "built for a different Container than the one whose "
                "scope is open on this connection; omit the container "
                "argument to resolve through the open scope"
            )
        # R13 bridge: honour FastAPI's dependency_overrides keyed by
        # service type — the mapping FastAPI itself cannot apply,
        # because the container resolves by type internally.
        app = conn.scope.get("app")
        app_overrides = getattr(app, "dependency_overrides", None) or {}
        if target in app_overrides:
            return await scope.resolve_override(app_overrides[target])
        return await scope.resolve(target, values=kwargs)

    conn_param = inspect.Parameter(
        CONN_PARAM, inspect.Parameter.KEYWORD_ONLY, annotation=HTTPConnection
    )
    _wrapper.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [*extra, conn_param]
    )
    _wrapper.__annotations__ = annotations
    _wrapper.__name__ = f"Inject({getattr(target, '__name__', target)})"
    return _wrapper
