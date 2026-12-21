"""The service registry: registrations, lifetimes, mappings.

A :class:`Container` is configured once at startup (the *composition
root*) and then only read at runtime. It owns the singleton instances
and their cleanup stack — singletons are closed when the container is
closed (normally from the app lifespan), never by a request scope
(contract rule R2 in COMPAT.md).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from typing import TYPE_CHECKING, Any

from fastscope.classification import (
    Kind,
    call_params,
    classify,
    init_params,
    resolved_params,
    validate_abstraction,
)
from fastscope.errors import CaptiveDependencyError
from fastscope.lifetimes import Lifetime

if TYPE_CHECKING:
    from fastscope.scope import Scope

_PRIMITIVES = (str, int, float, bool, bytes)


class Container:
    """Registry of services with ASP.NET Core-style lifetimes."""

    def __init__(self) -> None:
        self.lifetimes: dict[Any, str] = {}
        self.kinds: dict[Any, Kind] = {}
        self.singletons: dict[Any, Any] = {}
        self.mappings: dict[Any, Any] = {}  # abstraction -> impl
        self.instances: dict[Any, Any] = {}  # pre-built registrations
        self._stack = AsyncExitStack()
        self._closed_instance_ids: set[int] = set()
        self._scope_dependency: Any = None
        self._closed = False
        self.overrides: dict[Any, Any] = {}

    # -- registration ---------------------------------------------------

    def register(
        self, target: Any, lifetime: str | None = None, *, as_type: Any = None
    ) -> Any:
        """Register a class/function, optionally as the implementation
        of an abstraction (ABC or Protocol) given in ``as_type``."""
        key = as_type if as_type is not None else target
        if as_type is not None:
            validate_abstraction(as_type, target)
            self.mappings[key] = target
        if lifetime is None:
            lifetime = self._default_lifetime(target)
        self.lifetimes[key] = Lifetime(lifetime).value
        self.kinds[target] = classify(target)
        return target

    def _default_lifetime(self, target: Any) -> str:
        # Value-producing shapes (callables, factories, functions) are
        # TRANSIENT by default — their result depends on call arguments,
        # so caching by class alone would return stale values.
        # Instance / context-manager shapes are SCOPED by default.
        kind = classify(target)
        if kind in (Kind.CLASS_INSTANCE, Kind.SYNC_CM, Kind.ASYNC_CM):
            return Lifetime.SCOPED.value
        return Lifetime.TRANSIENT.value

    def _add(self, lifetime: Lifetime, service: Any, impl: Any = None) -> Any:
        impl = impl if impl is not None else service
        validate_abstraction(service, impl)
        if impl is not service:
            self.mappings[service] = impl
        self.lifetimes[service] = lifetime.value
        self.kinds[impl] = classify(impl)
        return impl

    def add_singleton(self, service: Any, impl: Any = None) -> Any:
        """One instance for the whole application lifetime."""
        return self._add(Lifetime.SINGLETON, service, impl)

    def add_scoped(self, service: Any, impl: Any = None) -> Any:
        """One instance per scope (per request / WS connection)."""
        return self._add(Lifetime.SCOPED, service, impl)

    def add_transient(self, service: Any, impl: Any = None) -> Any:
        """A new instance on every resolution."""
        return self._add(Lifetime.TRANSIENT, service, impl)

    def register_instance(self, instance: Any, *, as_type: Any = None) -> Any:
        """Register an already-built object (the INSTANCE lifetime): a
        singleton whose construction the user controls."""
        key = as_type if as_type is not None else type(instance)
        if as_type is not None:
            validate_abstraction(as_type, type(instance))
        self.instances[key] = instance
        self.lifetimes[key] = Lifetime.SINGLETON.value
        return instance

    # -- lookup ---------------------------------------------------------

    def lifetime_of(self, target: Any) -> str:
        if target not in self.lifetimes:
            self.register(target)
        return self.lifetimes[target]

    def kind_of(self, target: Any) -> Kind:
        impl = self.mappings.get(target, target)
        if impl not in self.kinds:
            # Classify ONLY. Routing this through register() would
            # also (re)write the lifetime dict — which clobbered the
            # SINGLETON lifetime of register_instance() registrations
            # back to the class default (scoped), producing
            # order-dependent false CaptiveDependencyErrors once an
            # Inject() for the type existed (ticket #19, bug 1).
            self.kinds[impl] = classify(impl)
        return self.kinds[impl]

    def _production_params(self, impl: Any) -> list:
        """The parameters the resolver must satisfy to *produce* a
        value for ``impl`` — constructor params for plain classes and
        context managers, the factory method's params for factory
        classes, ``__call__`` params for callable classes, and the
        function's own params for function producers."""
        kind = self.kind_of(impl)
        if kind in (Kind.SYNC_FACTORY, Kind.ASYNC_FACTORY):
            method = getattr(impl, getattr(impl, "__di_factory__"))
            return resolved_params(method, method, drop_first=False)
        if kind in (
            Kind.SYNC_CALLABLE,
            Kind.ASYNC_CALLABLE,
            Kind.SYNC_GEN_CALL,
            Kind.ASYNC_GEN_CALL,
        ):
            return call_params(impl)
        if kind in (
            Kind.SYNC_FUNCTION,
            Kind.ASYNC_FUNCTION,
            Kind.SYNC_GEN_FUNCTION,
            Kind.ASYNC_GEN_FUNCTION,
        ):
            return resolved_params(impl, impl, drop_first=False)
        return init_params(impl)

    def check_captive(self, root_key: Any) -> None:
        """Reject singleton → scoped graphs (captive dependencies):
        the scoped instance would silently live as long as the
        singleton. Mirrors .NET's ValidateScopes. Walks the
        *production* params of every shape — walking only __init__
        missed factories/callables whose constructor does not declare
        the scoped dependency (ticket #19, bug 2)."""
        seen: set[Any] = set()
        stack = [root_key]
        while stack:
            key = stack.pop()
            if key in seen or not isinstance(key, type):
                continue
            seen.add(key)
            impl = self.mappings.get(key, key)
            if not isinstance(impl, type):
                continue
            for param in self._production_params(impl):
                ann = param.annotation
                if isinstance(ann, type) and ann not in _PRIMITIVES:
                    if self.lifetime_of(ann) == Lifetime.SCOPED.value:
                        raise CaptiveDependencyError(
                            f"captive dependency: singleton {root_key!r} "
                            f"depends on scoped {ann!r}"
                        )
                    stack.append(ann)

    # -- test overrides ---------------------------------------------------

    @contextmanager
    def override(self, service: Any, replacement: Any) -> Iterator[Container]:
        """Temporarily replace a service registration (test doubles).

        ``replacement`` follows the override semantics of contract
        rule R13: an instance is used as-is, a class is resolved
        through the container, any other callable is called with no
        arguments (awaited if it returns a coroutine). The previous
        state is restored on exit. The same semantics apply to values
        placed in FastAPI's ``app.dependency_overrides`` keyed by
        service type, which the ``Inject`` bridge honours.
        """
        sentinel = object()
        previous = self.overrides.get(service, sentinel)
        self.overrides[service] = replacement
        try:
            yield self
        finally:
            if previous is sentinel:
                self.overrides.pop(service, None)
            else:
                self.overrides[service] = previous

    def clear_overrides(self) -> None:
        self.overrides.clear()

    # -- scopes & shutdown ------------------------------------------------

    def new_scope(self) -> Scope:
        """Open a new resolution scope (one per request/connection)."""
        from fastscope.scope import Scope

        return Scope(self)

    @property
    def cleanup_stack(self) -> AsyncExitStack:
        """The container-level stack that owns singleton cleanup."""
        return self._stack

    async def aclose(self) -> None:
        """Close every singleton (LIFO) and every registered instance.
        Idempotent; called by the app lifespan at shutdown."""
        if self._closed:
            return
        self._closed = True
        await self._stack.aclose()
        for instance in self.instances.values():
            await self._close_instance(instance)

    async def _close_instance(self, instance: Any) -> None:
        if id(instance) in self._closed_instance_ids:
            return
        self._closed_instance_ids.add(id(instance))
        aclose = getattr(instance, "aclose", None)
        if callable(aclose):
            await aclose()
        elif callable(getattr(instance, "close", None)):
            instance.close()

    def __repr__(self) -> str:
        return (
            f"Container(registrations={len(self.lifetimes)}, "
            f"singletons={len(self.singletons)})"
        )
