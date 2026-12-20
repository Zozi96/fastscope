# FastScope

Class-based controllers and ASP.NET Core / NestJS-style dependency injection
for [FastAPI](https://fastapi.tiangolo.com). Pure Python.

```python
services.add_scoped(IUserRepository, SqlUserRepository)   # interface -> impl
services.add_scoped(UserService)
services.add_singleton(Settings)

@controller("/users")
class UsersController:
    def __init__(self, svc: UserService): ...
```

> **Status: design / spike phase — the API above is the target, not yet
> implemented.** What exists today: a validated dependency-injection design
> (class dependencies in sync and async forms, singleton/scoped/transient/
> instance lifetimes, ABC and Protocol service registration) and a series of
> FastAPI compatibility spikes that pin down every FastAPI internal the
> library must interoperate with before implementation starts.

## Why

FastAPI leaves application architecture to each team: its `Depends` has no
app scope, no constructor injection for controllers, and no service
registration by abstraction. FastScope adds that layer — controllers as
classes, services resolved by type with explicit lifetimes, interfaces as
`typing.Protocol` or ABCs — without replacing FastAPI's routing, validation
or OpenAPI generation.

A Rust core (pydantic-style) was evaluated and **rejected on measurement**:
a PyO3 compiled-plan resolver benchmarked at 1.35–1.63× over pure Python,
below the 3× bar set for it, because dependency resolution is orchestration
of Python callables, not computation over data.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Work is tracked as tracer-bullet issues in this repository: compatibility
spikes first (issues #2–#7), a compatibility matrix and integration contract
(#8) as the gate, then the library itself (#9–#13).

## License

MIT
