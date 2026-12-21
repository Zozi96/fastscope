"""The service registry: registrations, lifetimes, mappings.

A :class:`Container` is configured once at startup (the *composition
root*) and then only read at runtime. It owns the singleton instances
and their cleanup stack — singletons are closed when the container is
closed (normally from the app lifespan), never by a request scope
(contract rule R2 in COMPAT.md).

Registration state lives in **one** compiled record per key
(:class:`~fastscope.registration.TargetSpec`, ticket #19): the four
parallel dicts this class used to keep (lifetimes / kinds / mappings
/ instances) drifted against each other — a ``kind_of()`` lookup
could clobber a ``register_instance`` lifetime, and the captive check
saw only constructor parameters. The spec is frozen at registration;
resolution performs no reflection.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from typing import TYPE_CHECKING, Any

from fastscope.classification import Kind, classify, validate_abstraction
from fastscope.errors import CaptiveDependencyError
from fastscope.lifetimes import Lifetime
from fastscope.registration import TargetSpec, compile_spec

if TYPE_CHECKING:
    from fastscope.scope import Scope

_PRIMITIVES = (str, int, float, bool, bytes)


class Container:
    """Registry of services with ASP.NET Core-style lifetimes."""

    def __init__(self) -> None:
        self._registrations: dict[Any, TargetSpec] = {}
        self.singletons: dict[Any, Any] = {}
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
        if lifetime is None:
            lifetime = self._default_lifetime(target)
        self._registrations[key] = compile_spec(
            key, target, Lifetime(lifetime).value
        )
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
        self._registrations[service] = compile_spec(
            service, impl, lifetime.value
        )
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
        self._registrations[key] = compile_spec(
            key, type(instance), Lifetime.SINGLETON.value, instance=instance
        )
        return instance

    # -- lookup ---------------------------------------------------------

    def __contains__(self, target: Any) -> bool:
        return target in self._registrations

    def spec_of(self, target: Any) -> TargetSpec:
        """The compiled spec for ``target``, auto-registering it with
        its default lifetime when it was never registered (resolving
        an unregistered concrete class is supported, as before)."""
        spec = self._registrations.get(target)
        if spec is None:
            self.register(target)
            spec = self._registrations[target]
        return spec

    def lifetime_of(self, target: Any) -> str:
        return self.spec_of(target).lifetime

    def kind_of(self, target: Any) -> Kind:
        """The target's Kind. Pure lookup — never writes registration
        state (the pre-#19 implementation routed through register()
        and clobbered instance lifetimes)."""
        spec = self._registrations.get(target)
        if spec is not None:
            return spec.kind
        return classify(target)

    def check_captive(self, root_key: Any) -> None:
        """Reject singleton → scoped graphs (captive dependencies):
        the scoped instance would silently live as long as the
        singleton. Mirrors .NET's ValidateScopes. Walks each spec's
        ``dependency_types`` — the production params of *every*
        shape (constructor, factory method, ``__call__``, function),
        not only ``__init__`` (ticket #19, bug 2)."""
        seen: set[Any] = set()
        stack = [root_key]
        while stack:
            key = stack.pop()
            if key in seen or not isinstance(key, type):
                continue
            seen.add(key)
            spec = self._registrations.get(key)
            if spec is None:
                continue
            for ann in spec.dependency_types:
                if ann in _PRIMITIVES:
                    continue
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
        for spec in self._registrations.values():
            if spec.has_instance:
                await self._close_instance(spec.instance)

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
            f"Container(registrations={len(self._registrations)}, "
            f"singletons={len(self.singletons)})"
        )
