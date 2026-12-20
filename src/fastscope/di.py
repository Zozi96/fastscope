"""Spike: class dependencies in every form — sync and async — for FastAPI.

The resolver is async-first and normalizes every dependency shape to a
classified plan at registration time:

  CLASS_INSTANCE   plain class, sync __init__ (DI) [+ optional async __ainit__]
  SYNC_CALLABLE    class with def __call__            -> value = call result
  ASYNC_CALLABLE   class with async def __call__      -> value = awaited result
  SYNC_GEN_CALL    class with generator __call__      -> value = yielded value
  ASYNC_GEN_CALL   class with async-gen __call__      -> value = yielded value
  SYNC_CM          class with __enter__/__exit__      -> value = __enter__ result
  ASYNC_CM         class with __aenter__/__aexit__    -> value = __aenter__ result
  SYNC_FACTORY     @dependency(factory="make") sync classmethod
  ASYNC_FACTORY    @dependency(factory="create") async classmethod
  + the same four shapes for plain functions.

Cleanup: instances exposing `aclose()` / `close()` (and every CM / generator
form) are registered on the scope's AsyncExitStack, closed LIFO at scope end.
"""
from __future__ import annotations

import inspect
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from enum import Enum
from typing import Any

from fastapi import Depends, Request


class Kind(str, Enum):
    CLASS_INSTANCE = "class_instance"
    SYNC_CALLABLE = "sync_callable"
    ASYNC_CALLABLE = "async_callable"
    SYNC_GEN_CALL = "sync_gen_callable"
    ASYNC_GEN_CALL = "async_gen_callable"
    SYNC_CM = "sync_cm"
    ASYNC_CM = "async_cm"
    SYNC_FACTORY = "sync_factory"
    ASYNC_FACTORY = "async_factory"
    SYNC_FUNCTION = "sync_function"
    ASYNC_FUNCTION = "async_function"
    SYNC_GEN_FUNCTION = "sync_gen_function"
    ASYNC_GEN_FUNCTION = "async_gen_function"


def _user_defined(cls: type, name: str) -> bool:
    return any(name in k.__dict__ for k in cls.__mro__ if k is not object)


def dependency(_cls=None, *, factory: str | None = None):
    """@dependency(factory="create") marks the factory classmethod to use."""
    def wrap(cls):
        cls.__di_factory__ = factory
        return cls
    return wrap(_cls) if _cls is not None else wrap


def classify(target) -> Kind:
    if not inspect.isclass(target):
        if inspect.isasyncgenfunction(target):
            return Kind.ASYNC_GEN_FUNCTION
        if inspect.isgeneratorfunction(target):
            return Kind.SYNC_GEN_FUNCTION
        if inspect.iscoroutinefunction(target):
            return Kind.ASYNC_FUNCTION
        return Kind.SYNC_FUNCTION
    factory = getattr(target, "__di_factory__", None)
    if factory:
        method = getattr(target, factory)
        return Kind.ASYNC_FACTORY if inspect.iscoroutinefunction(method) else Kind.SYNC_FACTORY
    if _user_defined(target, "__aenter__"):
        return Kind.ASYNC_CM
    if _user_defined(target, "__enter__"):
        return Kind.SYNC_CM
    if _user_defined(target, "__call__"):
        call = target.__call__
        if inspect.isasyncgenfunction(call):
            return Kind.ASYNC_GEN_CALL
        if inspect.isgeneratorfunction(call):
            return Kind.SYNC_GEN_CALL
        if inspect.iscoroutinefunction(call):
            return Kind.ASYNC_CALLABLE
        return Kind.SYNC_CALLABLE
    return Kind.CLASS_INSTANCE


def _sig_params(sig: inspect.Signature, drop_first: bool) -> list[inspect.Parameter]:
    params = list(sig.parameters.values())
    if drop_first and params:
        params = params[1:]  # self
    return [p for p in params
            if p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)]


def _init_params(cls: type) -> list[inspect.Parameter]:
    if cls.__init__ is object.__init__:
        return []
    return _sig_params(inspect.signature(cls), drop_first=False)


def _call_params(cls: type) -> list[inspect.Parameter]:
    return _sig_params(inspect.signature(cls.__call__), drop_first=True)


class Lifetime(str, Enum):
    """The three common DI lifetimes (ASP.NET Core / NestJS scopes)."""
    SINGLETON = "singleton"  # one instance for the whole app/process
    SCOPED = "scoped"        # one instance per scope (= per request)
    TRANSIENT = "transient"  # a new instance on every resolution


def _is_protocol(cls) -> bool:
    return bool(getattr(cls, "_is_protocol", False))


def validate_abstraction(abstraction, impl):
    """Registration-time check for an abstraction -> implementation mapping.

    - ABC: impl must be a subclass (nominal, like a C# interface impl).
    - Protocol: impl must structurally provide the protocol's methods
      (no inheritance required); abstract impls are rejected for both.
    """
    if not isinstance(impl, type):
        raise TypeError("implementation must be a class")
    if inspect.isabstract(impl):
        raise TypeError(f"{impl.__name__} is abstract and cannot be instantiated")
    if abstraction is impl:
        return
    # Protocol first: a Protocol's metaclass also derives from ABCMeta,
    # so the ABC branch would swallow it and demand nominal inheritance.
    if _is_protocol(abstraction):
        required = set()
        for klass in abstraction.__mro__:
            if klass in (object,) or klass.__name__ in ("Protocol", "Generic"):
                continue
            required |= {n for n, v in klass.__dict__.items()
                         if callable(v) and not n.startswith("_")}
        missing = [n for n in sorted(required) if not callable(getattr(impl, n, None))]
        if missing:
            raise TypeError(
                f"{impl.__name__} does not satisfy Protocol "
                f"{abstraction.__name__}: missing {missing}")
    else:
        from abc import ABCMeta
        if isinstance(abstraction, ABCMeta):
            if not issubclass(impl, abstraction):
                raise TypeError(
                    f"{impl.__name__} does not implement ABC {abstraction.__name__}")


class Container:
    def __init__(self):
        self.lifetimes: dict[Any, str] = {}
        self.kinds: dict[Any, Kind] = {}
        self.singletons: dict[Any, Any] = {}
        self.mappings: dict[Any, Any] = {}    # abstraction -> implementation
        self.instances: dict[Any, Any] = {}   # pre-built instance registrations

    # -- registration -----------------------------------------------------
    def register(self, target, lifetime: str | None = None, *, as_type=None):
        """Register a class/function, optionally as the implementation of
        an abstraction (ABC or Protocol) given in `as_type`."""
        key = as_type if as_type is not None else target
        if as_type is not None:
            validate_abstraction(as_type, target)
            self.mappings[key] = target
        if lifetime is None:
            lifetime = self._default_lifetime(target)
        self.lifetimes[key] = Lifetime(lifetime).value
        self.kinds[target] = classify(target)
        return target

    def _default_lifetime(self, target) -> str:
        # Value-producing shapes (callables, factories, functions) are
        # TRANSIENT by default — their result depends on call arguments, so
        # caching by class alone would return stale values.
        # Instance / context-manager shapes are SCOPED by default.
        kind = classify(target)
        return Lifetime.SCOPED.value if kind in (
            Kind.CLASS_INSTANCE, Kind.SYNC_CM, Kind.ASYNC_CM) else Lifetime.TRANSIENT.value

    def _add(self, lifetime, service, impl=None):
        impl = impl if impl is not None else service
        validate_abstraction(service, impl)
        if impl is not service:
            self.mappings[service] = impl
        self.lifetimes[service] = lifetime.value
        self.kinds[impl] = classify(impl)
        return impl

    def add_singleton(self, service, impl=None):
        return self._add(Lifetime.SINGLETON, service, impl)

    def add_scoped(self, service, impl=None):
        return self._add(Lifetime.SCOPED, service, impl)

    def add_transient(self, service, impl=None):
        return self._add(Lifetime.TRANSIENT, service, impl)

    def register_instance(self, instance, *, as_type=None):
        """Register an already-built object: the INSTANCE lifetime —
        effectively a singleton with the object supplied by the user."""
        key = as_type if as_type is not None else type(instance)
        if as_type is not None:
            validate_abstraction(as_type, type(instance))
        self.instances[key] = instance
        self.lifetimes[key] = Lifetime.SINGLETON.value
        return instance

    # -- lookup -------------------------------------------------------------
    def lifetime_of(self, target) -> str:
        if target not in self.lifetimes:
            self.register(target)
        return self.lifetimes[target]

    def kind_of(self, target) -> Kind:
        impl = self.mappings.get(target, target)
        if impl not in self.kinds:
            self.register(impl)
        return self.kinds[impl]

    def check_captive(self, root_key):
        """Singleton -> scoped is a captive dependency (.NET ValidateScopes):
        the scoped instance would silently live as long as the singleton."""
        seen: set = set()
        stack = [root_key]
        while stack:
            key = stack.pop()
            if key in seen or not isinstance(key, type):
                continue
            seen.add(key)
            impl = self.mappings.get(key, key)
            if not isinstance(impl, type):
                continue
            for p in _init_params(impl):
                ann = p.annotation
                if isinstance(ann, type) and ann not in (str, int, float, bool, bytes):
                    if self.lifetime_of(ann) == Lifetime.SCOPED.value:
                        raise ValueError(
                            f"captive dependency: singleton {root_key!r} "
                            f"depends on scoped {ann!r}")
                    stack.append(ann)

    def new_scope(self) -> "Scope":
        return Scope(self)


class Scope:
    """One resolution scope (per request). Async context manager."""

    def __init__(self, container: Container):
        self.container = container
        self.stack = AsyncExitStack()
        self.cache: dict[Any, Any] = {}
        self._resolving: set[Any] = set()

    async def __aenter__(self):
        await self.stack.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self.stack.__aexit__(*exc)

    # -- parameter resolution -------------------------------------------
    async def _kwargs(self, params, values: dict) -> dict:
        out = {}
        for p in params:
            ann = p.annotation
            if ann is not inspect.Parameter.empty and isinstance(ann, type) \
                    and ann not in (str, int, float, bool, bytes):
                out[p.name] = await self.resolve(ann, values)
            elif p.name in values:
                out[p.name] = values[p.name]
            elif p.default is not inspect.Parameter.empty:
                out[p.name] = p.default
            else:
                raise ValueError(f"cannot resolve parameter '{p.name}'")
        return out

    def _register_cleanup(self, obj):
        aclose = getattr(obj, "aclose", None)
        if callable(aclose):
            self.stack.push_async_callback(aclose)
        elif callable(getattr(obj, "close", None)):
            self.stack.callback(obj.close)

    def _build_instance(self, cls, kwargs):
        return cls(**kwargs)

    # -- main entry -------------------------------------------------------
    async def resolve(self, target, values: dict | None = None):
        values = values or {}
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
            raise ValueError(f"cycle detected at {target!r}")
        self._resolving.add(target)
        try:
            impl = self.container.mappings.get(target, target)
            value = await self._produce(impl, values)
        finally:
            self._resolving.discard(target)
        if lifetime == Lifetime.SCOPED.value:
            self.cache[target] = value
        elif lifetime == Lifetime.SINGLETON.value:
            self.container.singletons[target] = value
        return value

    async def _produce(self, target, values):
        kind = self.container.kind_of(target)

        if kind in (Kind.SYNC_FUNCTION, Kind.ASYNC_FUNCTION,
                    Kind.SYNC_GEN_FUNCTION, Kind.ASYNC_GEN_FUNCTION):
            params = _sig_params(inspect.signature(target), drop_first=False)
            kwargs = await self._kwargs(params, values)
            if kind is Kind.SYNC_FUNCTION:
                return target(**kwargs)
            if kind is Kind.ASYNC_FUNCTION:
                return await target(**kwargs)
            if kind is Kind.SYNC_GEN_FUNCTION:
                gen = target(**kwargs)
                return self.stack.enter_context(contextmanager(lambda: gen)())
            agen = target(**kwargs)
            return await self.stack.enter_async_context(asynccontextmanager(lambda: agen)())

        cls = target
        if kind in (Kind.SYNC_FACTORY, Kind.ASYNC_FACTORY):
            method = getattr(cls, cls.__di_factory__)
            kwargs = await self._kwargs(
                _sig_params(inspect.signature(method), drop_first=False), values)
            result = method(**kwargs)
            if kind is Kind.ASYNC_FACTORY:
                result = await result
            self._register_cleanup(result)
            return result

        if kind in (Kind.SYNC_CM, Kind.ASYNC_CM, Kind.CLASS_INSTANCE):
            kwargs = await self._kwargs(_init_params(cls), values)
            instance = self._build_instance(cls, kwargs)
            if kind is Kind.SYNC_CM:
                return self.stack.enter_context(instance)
            if kind is Kind.ASYNC_CM:
                return await self.stack.enter_async_context(instance)
            # plain class: optional async two-phase init, optional cleanup
            ainit = getattr(instance, "__ainit__", None)
            if callable(ainit):
                await ainit()
            self._register_cleanup(instance)
            return instance

        # callable classes: build instance (config via __init__ defaults /
        # DI-typed params), then invoke __call__ with its own resolved params.
        init_kwargs = {}
        for p in _init_params(cls):
            if p.annotation is not inspect.Parameter.empty and isinstance(p.annotation, type) \
                    and p.annotation not in (str, int, float, bool, bytes):
                init_kwargs[p.name] = await self.resolve(p.annotation, values)
            elif p.default is inspect.Parameter.empty:
                raise ValueError(
                    f"{cls.__name__}.__init__ param '{p.name}' is not injectable; "
                    "register a pre-built instance instead")
        instance = self._build_instance(cls, init_kwargs)
        kwargs = await self._kwargs(_call_params(cls), values)
        if kind is Kind.SYNC_CALLABLE:
            return instance(**kwargs)
        if kind is Kind.ASYNC_CALLABLE:
            return await instance(**kwargs)
        if kind is Kind.SYNC_GEN_CALL:
            gen = instance(**kwargs)
            return self.stack.enter_context(contextmanager(lambda: gen)())
        if kind is Kind.ASYNC_GEN_CALL:
            agen = instance(**kwargs)
            return await self.stack.enter_async_context(asynccontextmanager(lambda: agen)())
        raise AssertionError(kind)


# -- FastAPI bridge -------------------------------------------------------

def scope_dependency(container: Container):
    """App-level yield dependency: opens one DI scope per request."""
    async def _scope(request: Request):
        async with container.new_scope() as scope:
            request.state.di_scope = scope
            yield scope
    return _scope


def Inject(target, container: Container):
    """Depends-compatible callable for a class/function dependency.

    For callable classes the generated wrapper carries the __call__
    signature (minus self), so FastAPI still parses/documents those
    parameters (query, headers, sub-Depends) exactly as with a function.
    """
    kind = container.kind_of(target)
    extra: list[inspect.Parameter] = []
    annotations: dict[str, Any] = {"request": Request}
    if kind in (Kind.SYNC_CALLABLE, Kind.ASYNC_CALLABLE,
                Kind.SYNC_GEN_CALL, Kind.ASYNC_GEN_CALL):
        extra = _call_params(target)
    elif kind in (Kind.SYNC_FUNCTION, Kind.ASYNC_FUNCTION,
                  Kind.SYNC_GEN_FUNCTION, Kind.ASYNC_GEN_FUNCTION):
        extra = _sig_params(inspect.signature(target), drop_first=False)
    for p in extra:
        if p.annotation is not inspect.Parameter.empty:
            annotations[p.name] = p.annotation

    async def _wrapper(request: Request, **kwargs):
        scope: Scope = request.state.di_scope
        return await scope.resolve(target, values=kwargs)

    params = [inspect.Parameter("request", inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                annotation=Request)] + extra
    _wrapper.__signature__ = inspect.Signature(params)
    _wrapper.__annotations__ = annotations
    return _wrapper
