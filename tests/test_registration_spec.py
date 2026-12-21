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
