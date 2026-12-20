"""Resolution scopes: one per request or WebSocket connection.

A :class:`Scope` is a unit of work: it caches scoped services, tracks
the resolution stack (cycle detection), and owns an exit stack that
closes everything it created, LIFO, when the scope ends — including
when the handler raised (contract rules R1, R3).

Production is a strategy dispatch on the target's :class:`Kind`.
Blocking sync production is offloaded to a threadpool, mirroring
FastAPI's treatment of sync dependencies (rule R7). Cleanup for
singletons is routed to the container's stack, never to this scope's
(rule R2).
"""
from __future__ import annotations

import inspect
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from typing import Any

from fastapi.concurrency import contextmanager_in_threadpool, run_in_threadpool

from fastscope.classification import (Kind, call_params, init_params,
                                      signature_params)
from fastscope.container import Container
from fastscope.errors import CircularDependencyError, ResolutionError
from fastscope.lifetimes import Lifetime

_PRIMITIVES = (str, int, float, bool, bytes)


class Scope:
    """One resolution scope. Use as ``async with container.new_scope()``.
    """

    def __init__(self, container: Container) -> None:
        self.container = container
        self.stack = AsyncExitStack()
        self.cache: dict[Any, Any] = {}
        self._resolving: set[Any] = set()
        self._producing_singleton = False

    async def __aenter__(self) -> "Scope":
        await self.stack.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> bool | None:
        return await self.stack.__aexit__(*exc)

    # -- main entry -----------------------------------------------------

    async def resolve(self, target: Any,
                      values: dict[str, Any] | None = None) -> Any:
        """Resolve ``target`` honouring its registered lifetime."""
        values = values or {}
        if target in self.container.overrides:
            return await self.resolve_override(
                self.container.overrides[target])
        if target in self.container.instances:
            return self.container.instances[target]
        lifetime = self.container.lifetime_of(target)
        if lifetime == Lifetime.SCOPED.value and target in self.cache:
            return self.cache[target]
        if lifetime == Lifetime.SINGLETON.value:
            if target in self.container.singletons:
                return self.container.singletons[target]
            self.container.check_captive(target)
        if target in self._resolving:
            raise CircularDependencyError(
                f"cycle detected at {target!r}")
        self._resolving.add(target)
        try:
            impl = self.container.mappings.get(target, target)
            if lifetime == Lifetime.SINGLETON.value:
                value = await self._produce_as_singleton(impl, values)
            else:
                value = await self._produce(impl, values)
        finally:
            self._resolving.discard(target)
        if lifetime == Lifetime.SCOPED.value:
            self.cache[target] = value
        elif lifetime == Lifetime.SINGLETON.value:
            self.container.singletons[target] = value
        return value

    async def resolve_override(self, replacement: Any) -> Any:
        """Apply the override semantics of contract rule R13 to a
        replacement value: class → resolve it; other callable → call
        it with no arguments (awaiting a coroutine result); anything
        else → the value itself (a pre-built instance)."""
        if inspect.isclass(replacement):
            return await self.resolve(replacement)
        if callable(replacement):
            result = replacement()
            if inspect.isawaitable(result):
                return await result
            return result
        return replacement

    async def _produce_as_singleton(self, impl: Any,
                                    values: dict[str, Any]) -> Any:
        previous = self._producing_singleton
        self._producing_singleton = True
        try:
            return await self._produce(impl, values)
        finally:
            self._producing_singleton = previous

    # -- parameter resolution -------------------------------------------

    async def _kwargs(self, params: list[inspect.Parameter],
                      values: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for param in params:
            ann = param.annotation
            if (ann is not inspect.Parameter.empty
                    and isinstance(ann, type)
                    and ann not in _PRIMITIVES):
                out[param.name] = await self.resolve(ann, values)
            elif param.name in values:
                out[param.name] = values[param.name]
            elif param.default is not inspect.Parameter.empty:
                out[param.name] = param.default
            else:
                raise ResolutionError(
                    f"cannot resolve parameter '{param.name}'")
        return out

    # -- cleanup routing --------------------------------------------------

    def _cleanup_stack(self) -> AsyncExitStack:
        if self._producing_singleton:
            return self.container.cleanup_stack
        return self.stack

    def _register_cleanup(self, obj: Any) -> None:
        stack = self._cleanup_stack()
        aclose = getattr(obj, "aclose", None)
        if callable(aclose):
            stack.push_async_callback(aclose)
        elif callable(getattr(obj, "close", None)):
            stack.callback(obj.close)

    # -- production strategies --------------------------------------------

    async def _produce(self, target: Any,
                       values: dict[str, Any]) -> Any:
        kind = self.container.kind_of(target)
        handler = _PRODUCERS[kind]
        return await handler(self, target, values)

    async def _produce_function(self, target: Any,
                                values: dict[str, Any]) -> Any:
        kind = self.container.kind_of(target)
        params = signature_params(inspect.signature(target),
                                  drop_first=False)
        kwargs = await self._kwargs(params, values)
        if kind is Kind.SYNC_FUNCTION:
            return await run_in_threadpool(target, **kwargs)
        if kind is Kind.ASYNC_FUNCTION:
            return await target(**kwargs)
        if kind is Kind.SYNC_GEN_FUNCTION:
            gen = target(**kwargs)
            cm = contextmanager(lambda: gen)()
            return await self._cleanup_stack().enter_async_context(
                contextmanager_in_threadpool(cm))
        agen = target(**kwargs)
        acm = asynccontextmanager(lambda: agen)()
        return await self._cleanup_stack().enter_async_context(acm)

    async def _produce_factory(self, target: type,
                               values: dict[str, Any]) -> Any:
        kind = self.container.kind_of(target)
        method = getattr(target, target.__di_factory__)
        params = signature_params(inspect.signature(method),
                                  drop_first=False)
        kwargs = await self._kwargs(params, values)
        if kind is Kind.SYNC_FACTORY:
            result = await run_in_threadpool(method, **kwargs)
        else:
            result = await method(**kwargs)
        self._register_cleanup(result)
        return result

    async def _produce_instance(self, target: type,
                                values: dict[str, Any]) -> Any:
        kind = self.container.kind_of(target)
        kwargs = await self._kwargs(init_params(target), values)
        instance = await run_in_threadpool(target, **kwargs)
        stack = self._cleanup_stack()
        if kind is Kind.SYNC_CM:
            return await stack.enter_async_context(
                contextmanager_in_threadpool(instance))
        if kind is Kind.ASYNC_CM:
            return await stack.enter_async_context(instance)
        # Plain class: optional async two-phase init, optional cleanup.
        ainit = getattr(instance, "__ainit__", None)
        if callable(ainit):
            await ainit()
        self._register_cleanup(instance)
        return instance

    async def _produce_callable(self, target: type,
                                values: dict[str, Any]) -> Any:
        kind = self.container.kind_of(target)
        init_kwargs: dict[str, Any] = {}
        for param in init_params(target):
            ann = param.annotation
            if (ann is not inspect.Parameter.empty
                    and isinstance(ann, type)
                    and ann not in _PRIMITIVES):
                init_kwargs[param.name] = await self.resolve(ann, values)
            elif param.default is inspect.Parameter.empty:
                raise ResolutionError(
                    f"{target.__name__}.__init__ param '{param.name}' is "
                    "not injectable; register a pre-built instance "
                    "instead")
        instance = await run_in_threadpool(target, **init_kwargs)
        kwargs = await self._kwargs(call_params(target), values)
        stack = self._cleanup_stack()
        if kind is Kind.SYNC_CALLABLE:
            return await run_in_threadpool(instance, **kwargs)
        if kind is Kind.ASYNC_CALLABLE:
            return await instance(**kwargs)
        if kind is Kind.SYNC_GEN_CALL:
            gen = instance(**kwargs)
            cm = contextmanager(lambda: gen)()
            return await stack.enter_async_context(
                contextmanager_in_threadpool(cm))
        agen = instance(**kwargs)
        acm = asynccontextmanager(lambda: agen)()
        return await stack.enter_async_context(acm)


_PRODUCERS = {
    Kind.SYNC_FUNCTION: Scope._produce_function,
    Kind.ASYNC_FUNCTION: Scope._produce_function,
    Kind.SYNC_GEN_FUNCTION: Scope._produce_function,
    Kind.ASYNC_GEN_FUNCTION: Scope._produce_function,
    Kind.SYNC_FACTORY: Scope._produce_factory,
    Kind.ASYNC_FACTORY: Scope._produce_factory,
    Kind.CLASS_INSTANCE: Scope._produce_instance,
    Kind.SYNC_CM: Scope._produce_instance,
    Kind.ASYNC_CM: Scope._produce_instance,
    Kind.SYNC_CALLABLE: Scope._produce_callable,
    Kind.ASYNC_CALLABLE: Scope._produce_callable,
    Kind.SYNC_GEN_CALL: Scope._produce_callable,
    Kind.ASYNC_GEN_CALL: Scope._produce_callable,
}
