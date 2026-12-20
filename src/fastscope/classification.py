"""Classification of dependency shapes and abstraction validation.

Every dependency — class or function, sync or async — is classified
once, at registration time, into a :class:`Kind`. The scope's producers
(a strategy per kind) then know exactly how to build, enter and clean
up the value, with no per-request introspection cost.
"""

from __future__ import annotations

import inspect
from abc import ABCMeta
from enum import Enum
from typing import Any, get_type_hints

from fastscope.errors import RegistrationError

__all__ = [
    "Kind",
    "classify",
    "dependency",
    "validate_abstraction",
    "init_params",
    "call_params",
    "resolved_params",
    "signature_params",
]


class Kind(str, Enum):
    """The fourteen dependency shapes FastScope can resolve."""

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


def dependency(_cls: type | None = None, *, factory: str | None = None) -> Any:
    """Mark a class whose instances come from a factory classmethod.

    Usage: ``@dependency(factory="create")`` — the named classmethod
    (sync or async) is called instead of the constructor.
    """

    def wrap(cls: type) -> type:
        cls.__di_factory__ = factory  # type: ignore[attr-defined]
        return cls

    return wrap(_cls) if _cls is not None else wrap


def _user_defined(cls: type, name: str) -> bool:
    return any(
        name in klass.__dict__ for klass in cls.__mro__ if klass is not object
    )


def classify(target: Any) -> Kind:
    """Classify a class or function into its dependency :class:`Kind`."""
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
        if inspect.iscoroutinefunction(method):
            return Kind.ASYNC_FACTORY
        return Kind.SYNC_FACTORY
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


def signature_params(
    sig: inspect.Signature, drop_first: bool
) -> list[inspect.Parameter]:
    """Parameters of a signature, minus ``self`` when asked, minus
    ``*args``/``**kwargs`` (never injectable)."""
    params = list(sig.parameters.values())
    if drop_first and params:
        params = params[1:]
    return [
        p
        for p in params
        if p.kind
        not in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        )
    ]


def resolved_params(
    sig_obj: Any, hints_obj: Any, *, drop_first: bool
) -> list[inspect.Parameter]:
    """Signature parameters with annotations resolved through
    ``typing.get_type_hints`` — so postponed annotations
    (``from __future__ import annotations``) and forward references
    resolve to real classes instead of strings the resolver cannot
    key on. Falls back to the raw annotations when the hints cannot
    be resolved (e.g. names local to a closure)."""
    sig = inspect.signature(sig_obj)
    try:
        hints = get_type_hints(hints_obj)
    except Exception:
        hints = {}
    params = signature_params(sig, drop_first=drop_first)
    if not hints:
        return params
    return [
        param.replace(annotation=hints.get(param.name, param.annotation))
        for param in params
    ]


def init_params(cls: type) -> list[inspect.Parameter]:
    """Injectable parameters of a class constructor."""
    if getattr(cls, "__init__") is object.__init__:
        return []
    return resolved_params(cls, cls.__init__, drop_first=False)  # type: ignore[misc]


def call_params(cls: type) -> list[inspect.Parameter]:
    """Injectable parameters of a callable class's ``__call__``."""
    return resolved_params(cls.__call__, cls.__call__, drop_first=True)


def _is_protocol(cls: Any) -> bool:
    return bool(getattr(cls, "_is_protocol", False))


def validate_abstraction(abstraction: Any, impl: Any) -> None:
    """Registration-time check for an abstraction → implementation map.

    - ABC: the implementation must be a subclass (nominal, like a C#
      interface implementation).
    - Protocol: the implementation must structurally provide the
      protocol's methods (no inheritance required).

    Abstract implementations are rejected for both.
    """
    if not isinstance(impl, type):
        raise RegistrationError("implementation must be a class")
    if inspect.isabstract(impl):
        raise RegistrationError(
            f"{impl.__name__} is abstract and cannot be instantiated"
        )
    if abstraction is impl:
        return
    # Protocol first: a Protocol's metaclass also derives from ABCMeta,
    # so the ABC branch would swallow it and demand nominal inheritance.
    if _is_protocol(abstraction):
        required: set[str] = set()
        for klass in abstraction.__mro__:
            if klass is object or klass.__name__ in ("Protocol", "Generic"):
                continue
            required |= {
                name
                for name, value in klass.__dict__.items()
                if callable(value) and not name.startswith("_")
            }
        missing = [
            name
            for name in sorted(required)
            if not callable(getattr(impl, name, None))
        ]
        if missing:
            raise RegistrationError(
                f"{impl.__name__} does not satisfy Protocol "
                f"{abstraction.__name__}: missing {missing}"
            )
    elif isinstance(abstraction, ABCMeta):
        if not issubclass(impl, abstraction):
            raise RegistrationError(
                f"{impl.__name__} does not implement ABC "
                f"{abstraction.__name__}"
            )
