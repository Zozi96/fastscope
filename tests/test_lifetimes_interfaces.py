import asyncio
from abc import ABC, abstractmethod
from typing import Protocol, runtime_checkable

import pytest

from fastscope.di import Container, Lifetime


def run(coro):
    return asyncio.run(coro)


# ---------- lifetimes ----------
class Counter:
    built = 0

    def __init__(self):
        Counter.built += 1


def test_three_lifetimes():
    async def main():
        c = Container()
        c.add_singleton(Counter)  # same key, three containers instead:
        c1, c2, c3 = Container(), Container(), Container()
        c1.add_singleton(Counter)
        c2.add_scoped(Counter)
        c3.add_transient(Counter)
        async with c1.new_scope() as s:
            a = await s.resolve(Counter)
        async with c1.new_scope() as s:
            assert await s.resolve(Counter) is a  # singleton: across scopes
        async with c2.new_scope() as s:
            b = await s.resolve(Counter)
            assert await s.resolve(Counter) is b  # scoped: within scope
        async with c2.new_scope() as s:
            assert (
                await s.resolve(Counter) is not b
            )  # scoped: new scope, new one
        async with c3.new_scope() as s:
            assert await s.resolve(Counter) is not await s.resolve(
                Counter
            )  # transient

    run(main())


def test_register_instance():
    async def main():
        c = Container()
        obj = Counter()
        c.register_instance(obj)
        async with c.new_scope() as s:
            assert await s.resolve(Counter) is obj

    run(main())


def test_captive_dependency_rejected():
    class ScopedDep:
        pass

    class BadSingleton:
        def __init__(self, dep: ScopedDep):
            self.dep = dep

    async def main():
        c = Container()
        c.add_scoped(ScopedDep)
        c.add_singleton(BadSingleton)
        async with c.new_scope() as s:
            with pytest.raises(ValueError, match="captive"):
                await s.resolve(BadSingleton)

    run(main())


# ---------- interfaces: ABC ----------
class IUserRepo(ABC):
    @abstractmethod
    def get_name(self, user_id: int) -> str: ...


class SqlUserRepo(IUserRepo):
    def get_name(self, user_id: int) -> str:
        return f"user-{user_id}"


class UserService:
    def __init__(self, repo: IUserRepo):  # depends on the abstraction only
        self.repo = repo


def test_abc_mapping():
    async def main():
        c = Container()
        c.add_scoped(IUserRepo, SqlUserRepo)
        c.add_scoped(UserService)
        async with c.new_scope() as s:
            svc = await s.resolve(UserService)
            assert isinstance(svc.repo, SqlUserRepo)
            assert isinstance(svc.repo, IUserRepo)
            assert svc.repo.get_name(7) == "user-7"

    run(main())


def test_abc_mapping_rejects_non_implementation():
    class NotARepo:
        def get_name(self, user_id: int) -> str:
            return "x"

    c = Container()
    with pytest.raises(TypeError, match="does not implement ABC"):
        c.add_scoped(IUserRepo, NotARepo)


def test_abc_itself_not_instantiable_as_impl():
    c = Container()
    with pytest.raises(TypeError, match="abstract"):
        c.add_scoped(IUserRepo, IUserRepo)


# ---------- interfaces: Protocol ----------
@runtime_checkable
class Cache(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str) -> None: ...


class MemoryCache:  # NOTE: does not inherit Cache — structural conformance
    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str) -> None:
        self.data[key] = value


class Handler:
    def __init__(self, cache: Cache):
        self.cache = cache


def test_protocol_mapping_structural():
    async def main():
        c = Container()
        c.add_singleton(Cache, MemoryCache)
        c.add_scoped(Handler)
        async with c.new_scope() as s:
            h = await s.resolve(Handler)
            assert isinstance(h.cache, MemoryCache)
            assert isinstance(h.cache, Cache)  # runtime_checkable
            h.cache.set("k", "v")
        async with c.new_scope() as s:
            h2 = await s.resolve(Handler)
            assert h2.cache is h.cache  # singleton across scopes
            assert h2.cache.get("k") == "v"

    run(main())


def test_protocol_mapping_rejects_missing_method():
    class OnlyGet:
        def get(self, key: str):
            return None

    c = Container()
    with pytest.raises(TypeError, match="does not satisfy Protocol"):
        c.add_scoped(Cache, OnlyGet)


def test_lifetime_enum_values():
    assert {lt.value for lt in Lifetime} == {
        "singleton",
        "scoped",
        "transient",
    }
