"""Class-based controllers: one class → one ``APIRouter``.

A controller is a scoped service whose methods are HTTP/WebSocket
handlers. Per request, the controller instance is resolved from the
current DI scope — so constructor injection works exactly as for any
other service — and the method is invoked with FastAPI-parsed
arguments. Registration follows contract rules R4 (signature fidelity:
``Annotated`` metadata, defaults and docstrings preserved), R5
(constructors are never API parameters) and R6 (explicit
``ClassName_method`` operation ids) from COMPAT.md.
"""

from __future__ import annotations

import functools
import inspect
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from fastscope.bridge import CONN_PARAM, get_scope
from fastscope.container import Container
from fastscope.lifetimes import Lifetime

__all__ = [
    "controller",
    "route",
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "websocket",
]


@dataclass(frozen=True)
class RouteSpec:
    """Metadata a route decorator stamps onto a controller method."""

    path: str
    methods: tuple[str, ...] | None = None  # None → WebSocket route
    options: dict[str, Any] = field(default_factory=dict)


def route(path: str, methods: list[str] | None = None, **options: Any) -> Any:
    """Generic route decorator; prefer the verb helpers below."""
    spec = RouteSpec(
        path=path,
        methods=tuple(m.upper() for m in methods) if methods else None,
        options=options,
    )

    def wrap(fn: Any) -> Any:
        fn.__fastscope_route__ = spec
        return fn

    return wrap


def _verb(method: str) -> Any:
    def decorator(path: str, **options: Any) -> Any:
        return route(path, methods=[method], **options)

    decorator.__name__ = method.lower()
    return decorator


get = _verb("GET")
post = _verb("POST")
put = _verb("PUT")
patch = _verb("PATCH")
delete = _verb("DELETE")
head = _verb("HEAD")
options = _verb("OPTIONS")


def websocket(path: str, **options: Any) -> Any:
    """Mark a controller method as a WebSocket route."""
    return route(path, methods=None, **options)


def _handler_for(cls: type, method_name: str, method: Any) -> Any:
    """Build the FastAPI endpoint for one controller method.

    The endpoint's signature is the method's signature minus ``self``,
    plus the private connection parameter; its body resolves the
    controller from the request scope and invokes the method (sync
    methods are offloaded to a threadpool, mirroring FastAPI).
    """
    params = [
        p
        for p in inspect.signature(method).parameters.values()
        if p.name != "self"
        and p.kind
        not in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        )
    ]
    annotations: dict[str, Any] = {
        name: ann
        for name, ann in getattr(method, "__annotations__", {}).items()
        if name != "self"
    }
    annotations[CONN_PARAM] = HTTPConnection

    @functools.wraps(method)
    async def handler(**kwargs: Any) -> Any:
        conn: HTTPConnection = kwargs.pop(CONN_PARAM)
        scope = get_scope(conn)
        instance = await scope.resolve(cls)
        bound = getattr(instance, method_name)
        if inspect.iscoroutinefunction(bound):
            return await bound(**kwargs)
        return await run_in_threadpool(bound, **kwargs)

    conn_param = inspect.Parameter(
        CONN_PARAM, inspect.Parameter.KEYWORD_ONLY, annotation=HTTPConnection
    )
    handler.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [*params, conn_param]
    )
    handler.__annotations__ = annotations
    return handler


def controller(
    container: Container, prefix: str = "", **router_options: Any
) -> Any:
    """Class decorator: build ``cls.router`` (an ``APIRouter``) from
    the route-decorated methods, in class-body order.

    The controller class itself is registered as a scoped service, so
    its constructor parameters are injected per request.
    """

    def wrap(cls: type) -> type:
        if cls not in container.lifetimes:
            container.register(cls, lifetime=Lifetime.SCOPED.value)
        router = APIRouter(prefix=prefix, **router_options)
        for name, member in vars(cls).items():
            spec = getattr(member, "__fastscope_route__", None)
            if spec is None:
                continue
            handler = _handler_for(cls, name, member)
            operation_id = f"{cls.__name__}_{name}"
            if spec.methods is None:
                router.add_api_websocket_route(
                    spec.path, handler, name=name, **spec.options
                )
            else:
                # name stays the method name (it drives the default
                # summary); operation_id is the explicit stable id (R6).
                router.add_api_route(
                    spec.path,
                    handler,
                    methods=list(spec.methods),
                    operation_id=operation_id,
                    **spec.options,
                )
        cls.router = router  # type: ignore[attr-defined]
        return cls

    return wrap
