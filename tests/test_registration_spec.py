"""Registration-state regressions and invariants (ticket #19).

Step 1 pins the two verified bugs on the current structure; step 2
(the frozen TargetSpec refactor) must keep every test here green:

- Bug 1: kind_of()/Inject() clobbered a register_instance lifetime
  (singleton -> scoped), causing an order-dependent false
  CaptiveDependencyError for singletons depending on that instance.
- Bug 2: check_captive walked only __init__ params, so factories and
  callables whose constructor hides the scoped dependency captured
  it silently.
"""

import asyncio
from collections.abc import Coroutine
from typing import Any

import pytest

from fastscope import CaptiveDependencyError, Container, Inject, dependency


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


class Settings:
    def __init__(self) -> None:
        self.name = "cfg"


class SingletonRoot:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings


def test_kind_of_does_not_clobber_instance_lifetime() -> None:
    box = Container()
    box.register_instance(Settings())
    assert box.lifetime_of(Settings) == "singleton"
    box.kind_of(Settings)
    assert box.lifetime_of(Settings) == "singleton"


def test_inject_does_not_clobber_instance_lifetime() -> None:
    box = Container()
    settings = box.register_instance(Settings())
    Inject(Settings, box)  # what defining an endpoint does
    assert box.lifetime_of(Settings) == "singleton"

    async def main() -> None:
        box.add_singleton(SingletonRoot)
        async with box.new_scope() as scope:
            root = await scope.resolve(SingletonRoot)
            assert root.settings is settings  # no false captive error
        await box.aclose()

    run(main())


class ScopedSession:
    pass


class FactoryBuilt:
    """The factory declares the scoped dependency; __init__ does not."""

    def __init__(self, label: str) -> None:
        self.label = label

    @classmethod
    def create(cls, session: ScopedSession) -> "FactoryBuilt":
        return cls(f"built-with-{type(session).__name__}")


dependency(factory="create")(FactoryBuilt)


def test_captive_detected_through_factory() -> None:
    async def main() -> None:
        box = Container()
        box.add_scoped(ScopedSession)
        box.add_singleton(FactoryBuilt)
        async with box.new_scope() as scope:
            with pytest.raises(CaptiveDependencyError):
                await scope.resolve(FactoryBuilt)
        await box.aclose()

    run(main())


class CallableSingleton:
    """__call__ declares the scoped dependency; __init__ does not."""

    def __call__(self, session: ScopedSession) -> str:
        return f"called-with-{type(session).__name__}"


def test_captive_detected_through_callable() -> None:
    async def main() -> None:
        box = Container()
        box.add_scoped(ScopedSession)
        box.add_singleton(CallableSingleton)
        async with box.new_scope() as scope:
            with pytest.raises(CaptiveDependencyError):
                await scope.resolve(CallableSingleton)
        await box.aclose()

    run(main())


def test_spec_is_frozen_and_compiled_once() -> None:
    import dataclasses

    box = Container()
    box.add_scoped(ScopedSession)
    spec = box.spec_of(ScopedSession)
    assert box.spec_of(ScopedSession) is spec  # same compiled record
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.lifetime = "singleton"  # type: ignore[misc]


def test_dependency_types_cover_all_production_shapes() -> None:
    box = Container()
    box.add_singleton(FactoryBuilt)
    assert ScopedSession in box.spec_of(FactoryBuilt).dependency_types
    box.add_singleton(CallableSingleton)
    spec = box.spec_of(CallableSingleton)
    assert ScopedSession in spec.dependency_types

    def factory_fn(session: ScopedSession) -> str:
        return "x"

    box.register(factory_fn)
    assert ScopedSession in box.spec_of(factory_fn).dependency_types


def test_registration_state_is_unified_and_private() -> None:
    box = Container()
    box.add_scoped(ScopedSession)
    for gone in ("lifetimes", "kinds", "mappings", "instances"):
        assert not hasattr(box, gone), gone
    assert isinstance(box.singletons, dict)  # stays accessible
    assert ScopedSession in box  # __contains__ over the registry


def test_spec_of_auto_registers_concrete_classes() -> None:
    box = Container()
    spec = box.spec_of(ScopedSession)  # never explicitly registered
    assert spec.lifetime == "scoped"
    assert spec.impl is ScopedSession


def test_inject_reads_impl_call_params_through_abstraction() -> None:
    import inspect
    from abc import ABC, abstractmethod

    class GreeterABC(ABC):
        @abstractmethod
        def __call__(self, name: str) -> str: ...

    class GreeterImpl(GreeterABC):
        def __call__(self, name: str = "world") -> str:
            return f"hello {name}"

    box = Container()
    box.add_transient(GreeterABC, GreeterImpl)
    wrapper = Inject(GreeterABC, box)
    params = inspect.signature(wrapper).parameters
    assert "name" in params  # from the impl's __call__, not the ABC's


def test_captive_still_detected_through_constructor() -> None:
    class CtorRoot:
        def __init__(self, session: ScopedSession) -> None:
            self.session = session

    async def main() -> None:
        box = Container()
        box.add_scoped(ScopedSession)
        box.add_singleton(CtorRoot)
        async with box.new_scope() as scope:
            with pytest.raises(CaptiveDependencyError):
                await scope.resolve(CtorRoot)
        await box.aclose()

    run(main())
