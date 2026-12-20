"""Standalone container use (ticket #18): the DI core resolves class
graphs with no FastAPI app, request or controller involved. Scopes
are opened manually — the pattern for jobs, CLIs, workers and tests.
This module deliberately never imports fastapi. It also uses
``from __future__ import annotations`` on purpose: constructor
injection must work with postponed (string) annotations, which the
resolver handles via typing.get_type_hints.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Coroutine
from typing import Any, Protocol

import pytest

from fastscope import (
    CaptiveDependencyError,
    CircularDependencyError,
    Container,
)
from fastscope.errors import ResolutionError


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


class AuditLog:
    def __init__(self) -> None:
        self.events: list[str] = []

    async def aclose(self) -> None:
        self.events.append("audit closed")


class DbSession:
    """Scoped async context manager at the bottom of the chain."""

    def __init__(self, audit: AuditLog) -> None:
        self.audit = audit
        self.closed = False

    async def __aenter__(self) -> "DbSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True
        self.audit.events.append("session closed")


class Repository:
    def __init__(self, session: DbSession) -> None:
        self.session = session


class ReportService:
    """A job-style service: no controller will ever invoke it."""

    def __init__(self, repo: Repository) -> None:
        self.repo = repo


def make_box() -> Container:
    box = Container()
    box.add_singleton(AuditLog)
    box.add_scoped(DbSession)
    box.add_scoped(Repository)
    box.add_scoped(ReportService)
    return box


def test_transitive_chain_resolves_without_fastapi() -> None:
    async def main() -> None:
        box = make_box()
        async with box.new_scope() as scope:
            svc = await scope.resolve(ReportService)
            assert isinstance(svc.repo.session, DbSession)
            # Scoped identity: the same session everywhere in the graph.
            again = await scope.resolve(DbSession)
            assert again is svc.repo.session
        await box.aclose()

    run(main())


def test_scopes_are_isolated_and_singletons_shared() -> None:
    async def main() -> None:
        box = make_box()
        async with box.new_scope() as scope:
            first = await scope.resolve(ReportService)
        async with box.new_scope() as scope:
            second = await scope.resolve(ReportService)
        assert first.repo.session is not second.repo.session
        assert first.repo.session.closed and second.repo.session.closed
        audit = box.singletons[AuditLog]
        assert audit.events == ["session closed", "session closed"]
        await box.aclose()
        assert audit.events[-1] == "audit closed"

    run(main())


def test_transient_is_fresh_per_resolution() -> None:
    class Stamp:
        pass

    async def main() -> None:
        box = Container()
        box.add_transient(Stamp)
        async with box.new_scope() as scope:
            assert await scope.resolve(Stamp) is not await scope.resolve(Stamp)
        await box.aclose()

    run(main())


class Store(ABC):
    @abstractmethod
    def name(self) -> str: ...


class MemoryStore(Store):
    def name(self) -> str:
        return "memory"


class Clock(Protocol):
    def label(self) -> str: ...


class SystemClock:
    def label(self) -> str:
        return "system"


def test_abstractions_resolve_standalone() -> None:
    async def main() -> None:
        box = Container()
        box.add_scoped(Store, MemoryStore)
        box.register(SystemClock, as_type=Clock)
        async with box.new_scope() as scope:
            assert (await scope.resolve(Store)).name() == "memory"
            assert (await scope.resolve(Clock)).label() == "system"
        await box.aclose()

    run(main())


def test_callable_and_function_producers_standalone() -> None:
    class Greeter:
        def __call__(self, name: str = "world") -> str:
            return f"hello {name}"

    def stamp_factory() -> str:
        return "from-function"

    async def main() -> None:
        box = Container()
        box.add_transient(Greeter)
        box.register(stamp_factory)  # keyed by the function itself
        async with box.new_scope() as scope:
            greeter = await scope.resolve(Greeter)
            assert greeter == "hello world"
            produced = await scope.resolve(stamp_factory)
            assert produced == "from-function"
        await box.aclose()

    run(main())


class NodeA:
    def __init__(self, b: "NodeB") -> None:
        self.b = b


class NodeB:
    def __init__(self, a: NodeA) -> None:
        self.a = a


class ScopedThing:
    pass


class SingletonRoot:
    def __init__(self, thing: ScopedThing) -> None:
        self.thing = thing


def test_captive_and_circular_are_errors_standalone() -> None:
    async def main() -> None:
        box = Container()
        box.add_scoped(ScopedThing)
        box.add_singleton(SingletonRoot)
        box.add_transient(NodeA)
        box.add_transient(NodeB)
        async with box.new_scope() as scope:
            with pytest.raises(CaptiveDependencyError):
                await scope.resolve(SingletonRoot)
            with pytest.raises(CircularDependencyError):
                await scope.resolve(NodeA)

            class NeedsScalar:
                def __init__(self, count: int) -> None:
                    self.count = count

            with pytest.raises(ResolutionError):
                # A primitive parameter with no default and no
                # supplied value cannot be produced by the container.
                await scope.resolve(NeedsScalar)
        await box.aclose()

    run(main())


def test_container_override_standalone() -> None:
    class FakeStore(Store):
        def name(self) -> str:
            return "fake"

    async def main() -> None:
        box = Container()
        box.add_scoped(Store, MemoryStore)
        async with box.new_scope() as scope:
            assert (await scope.resolve(Store)).name() == "memory"
        with box.override(Store, FakeStore()):
            async with box.new_scope() as scope:
                assert (await scope.resolve(Store)).name() == "fake"
        await box.aclose()

    run(main())
