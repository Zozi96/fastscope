"""Compiled registration records (ticket #19, candidate 1).

Every registration on a :class:`~fastscope.container.Container` is
compiled **once**, at registration time, into a frozen
:class:`TargetSpec`: the requested key, the implementation, the
lifetime, the classified :class:`~fastscope.classification.Kind`,
and every parameter list the resolver or the bridge will ever need —
already resolved through ``typing.get_type_hints``.

This replaces the four parallel dicts (lifetimes / kinds / mappings
/ instances) that used to drift against each other — the drift is
what let ``kind_of()`` clobber a ``register_instance`` lifetime and
left the captive check blind to non-constructor dependency shapes.
One record per key, immutable after compilation: resolution reads
the spec and performs **zero** reflection.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any

from fastscope.classification import (
    Kind,
    call_params,
    classify,
    init_params,
    resolved_params,
)

_UNSET = object()

_CALLABLE_KINDS = (
    Kind.SYNC_CALLABLE,
    Kind.ASYNC_CALLABLE,
    Kind.SYNC_GEN_CALL,
    Kind.ASYNC_GEN_CALL,
)
_FUNCTION_KINDS = (
    Kind.SYNC_FUNCTION,
    Kind.ASYNC_FUNCTION,
    Kind.SYNC_GEN_FUNCTION,
    Kind.ASYNC_GEN_FUNCTION,
)
_FACTORY_KINDS = (Kind.SYNC_FACTORY, Kind.ASYNC_FACTORY)


@dataclass(frozen=True)
class TargetSpec:
    """Immutable compiled registration for one requested key."""

    key: Any
    impl: Any
    lifetime: str
    kind: Kind
    instance: Any = _UNSET
    init_params: tuple[inspect.Parameter, ...] = ()
    call_params: tuple[inspect.Parameter, ...] = ()
    factory_params: tuple[inspect.Parameter, ...] = ()
    fastapi_params: tuple[inspect.Parameter, ...] = ()
    factory: str | None = None
    dependency_types: tuple[type, ...] = field(default=())

    @property
    def has_instance(self) -> bool:
        """True for ``register_instance`` registrations."""
        return self.instance is not _UNSET


def _types_of(
    params: tuple[inspect.Parameter, ...],
) -> tuple[type, ...]:
    return tuple(
        param.annotation
        for param in params
        if isinstance(param.annotation, type)
    )


def compile_spec(
    key: Any,
    impl: Any,
    lifetime: str,
    instance: Any = _UNSET,
) -> TargetSpec:
    """Compile the frozen spec for one registration.

    Parameter lists are computed per production shape, exactly once:
    constructor params for instance/context-manager shapes, the
    factory method's params for factory shapes, ``__call__`` params
    for callable shapes (also exposed as the FastAPI params), and the
    function's own params for function producers.
    ``dependency_types`` collects the class-typed annotations across
    the production params — what the captive check walks.
    """
    kind = classify(impl) if instance is _UNSET else classify(type(impl))
    if instance is not _UNSET:
        return TargetSpec(
            key=key,
            impl=type(instance),
            lifetime=lifetime,
            kind=kind,
            instance=instance,
        )
    init: tuple[inspect.Parameter, ...] = ()
    call: tuple[inspect.Parameter, ...] = ()
    factory_params: tuple[inspect.Parameter, ...] = ()
    fastapi: tuple[inspect.Parameter, ...] = ()
    factory: str | None = None
    if kind in _FACTORY_KINDS:
        factory = getattr(impl, "__di_factory__")
        method = getattr(impl, factory)
        factory_params = tuple(
            resolved_params(method, method, drop_first=False)
        )
        deps = _types_of(factory_params)
    elif kind in _CALLABLE_KINDS:
        init = tuple(init_params(impl))
        call = tuple(call_params(impl))
        fastapi = call
        deps = _types_of(init) + _types_of(call)
    elif kind in _FUNCTION_KINDS:
        fastapi = tuple(resolved_params(impl, impl, drop_first=False))
        deps = _types_of(fastapi)
    else:  # CLASS_INSTANCE, SYNC_CM, ASYNC_CM
        init = tuple(init_params(impl))
        deps = _types_of(init)
    return TargetSpec(
        key=key,
        impl=impl,
        lifetime=lifetime,
        kind=kind,
        init_params=init,
        call_params=call,
        factory_params=factory_params,
        fastapi_params=fastapi,
        factory=factory,
        dependency_types=deps,
    )
