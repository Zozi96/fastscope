# FastScope — FastAPI Compatibility Matrix & Integration Contract

Status: **the gate between the compatibility spikes and the library.**
Evidence: `spikes/fastapi-compat/` (90 tests, FastAPI 0.168.3, Python
3.11–3.13). Every row below was verified by a runnable test, not read
from documentation. Classifications: **direct** (works as-is),
**adapter** (FastScope adds a thin layer or a rule), **conflict**
(cannot be had both ways — the contract decides).

## 1. Compatibility matrix

### Routing & controllers (spike #2)

| Feature | Class | Rule |
|---|---|---|
| `include_router` nesting, prefixes, tags | direct | One controller class → one `APIRouter`. |
| Router-level `dependencies=[...]` | direct | Viable per-router scope hook. |
| Path converters, enum/float validation | direct | Annotation-driven. |
| Route order = registration order | direct | Controller method order = class body order. |
| Trailing-slash redirect | direct | — |
| HEAD / OPTIONS on GET routes | adapter | Neither is auto-answered (405). No implicit promises; OPTIONS comes from CORS. |
| Bound method as handler | direct | Params + OpenAPI from the bound signature. |
| Raw class function as handler | conflict | `self` becomes a query param. Handlers are always bound or signature-rewritten. |
| WebSocket routes + `Depends` | direct | See the WS scope rule in §2 (R9). |
| Custom `APIRoute` (`route_class=`) | direct | Composes unchanged. |
| `url_path_for` / route names | direct | Stable names derived from class + method. |

### Dependency engine (spike #3)

| Feature | Class | Rule |
|---|---|---|
| Per-request dependency cache | direct | Semantically identical to FastScope **scoped**. |
| `use_cache=False` | direct | Analogous to **transient** inside FastAPI's world. |
| Cross-request caching | — | Does not exist in FastAPI; **singleton** is FastScope-only. |
| Yield deps: open during handler, exceptions thrown in | direct | Scoped cleanup receives handler exceptions the same way. |
| `scope="function"` vs `scope="request"` teardown | adapter | On 0.168.3 both close after the response body (streaming included). FastScope scope rides the whole-response lifetime. |
| Sync deps / sync handlers | adapter | FastAPI offloads them to a threadpool. The resolver must offload blocking sync production identically (R7). |
| Class as `Depends()` | direct | `__init__` becomes API params — for param-carriers only, never for services (R5). |
| Callable instance as dependency | direct | The trick `Inject` builds on. |
| Security dependencies | direct | Ordinary callables; no special engine path. |
| `Request` at any graph depth | direct | Scope travels via connection state. |

### Parameters & validation (spike #4)

| Feature | Class | Rule |
|---|---|---|
| Path/Query/Header/Cookie/Body/Form/File | direct | Signature is the contract; `Annotated` metadata preserved verbatim (R4). |
| 422 shape `{detail:[{loc,msg,type,input}]}` | direct | FastScope never re-maps validation errors (R3). |
| Pydantic body models | direct | Untouched by handler style. |
| Form/File | adapter | Needs optional `python-multipart` → extras pattern (R11). |
| `SecurityScopes` | adapter | Only populated inside a `Security(..., scopes=[...])` dependency (R10). |
| Params on callable-class deps via `Inject` | direct | Wrapper re-declares `__call__` params; they reach parsing + OpenAPI. |

### Responses & OpenAPI (spike #5)

| Feature | Class | Rule |
|---|---|---|
| `response_model` filtering, status codes, response classes | direct | Applied after the handler returns. |
| Background tasks | adapter | Run **after** scope teardown — scoped services must never flow into them (R8). |
| Streaming responses | direct | Scope outlives the body (see yield scopes). |
| OpenAPI of class app vs function app | direct | **Identical schemas** for bound-method registration. Permanent regression test (R12). |
| `operationId` | adapter | Derived from `__name__`; controllers generate explicit `ClassName_method` ids (R6). |

### Overrides, testing, lifespan (spike #6)

| Feature | Class | Rule |
|---|---|---|
| `dependency_overrides` on native deps | direct | Keyed by exact callable. |
| Overriding an `Inject` wrapper object | direct | Works when the user kept the wrapper reference. |
| `dependency_overrides` **by service type** | conflict → bridged in #12 | Container resolves by type internally. Bridge semantics defined in R13. |
| TestClient without `with` | direct | Lifespan does not run — tests must use `with TestClient(app)`. |
| Singleton cleanup | conflict → fixed in #9 | Was: closed by the first request's teardown. Contract: container-level stack closed by the lifespan (R2). |

### Cross-cutting (spike #7)

| Feature | Class | Rule |
|---|---|---|
| Pure ASGI middleware | direct | Runs before routing; cannot see scoped services (R14). |
| `BaseHTTPMiddleware` | direct | Connection state (and the DI scope in it) survives its request rebuild. |
| Exception handlers (domain / HTTP / validation) | direct | FastScope adds none of its own to the request path (R3). |
| Scoped cleanup on dependency/handler exceptions | direct | Guaranteed; pinned as permanent regression. |
| CORS | direct | Preflight is the middleware's job. |
| Mounted sub-applications | adapter | Isolated DI worlds: own scope dependency, own container (R14). |

### Docs generation & remaining surface (spike #14)

| Feature | Class | Rule |
|---|---|---|
| **Swagger OAuth2 login form, end-to-end** | direct | Scheme → Authorize form → `/docs/oauth2-redirect` → form-encoded token endpoint → authorized call. Free **iff** auth stays an ordinary FastAPI dependency chain (R10). |
| HTTP Basic / API key schemes | direct | Appear in `securitySchemes`; Basic answers `WWW-Authenticate`. |
| Tags metadata, summary, docstring description, deprecated, extra responses, examples, callbacks, webhooks, `root_path`, custom `app.openapi`, disabled docs | direct | Controller registration must pass metadata through and preserve method docstrings (R4). |
| Parameter models (`Annotated[Model, Query()]`) | direct | Fields expand into parameters; for API param objects, not services. |
| All HTTP methods, StaticFiles, FileResponse, GZip/TrustedHost/HTTPSRedirect middleware | direct | Uniform. |
| SessionMiddleware | adapter | Needs optional `itsdangerous` → extras pattern (R11). |
| FastScope scope over WebSocket | conflict → fixed in #9 | `Request` is not injected on WS routes. Fix: `HTTPConnection`-typed connection parameter (R9). |

## 2. Integration contract

The rules the library implementation (#9–#13) must obey. Each rule is
testable; the library test suite pins them.

- **R1 — One scope per request/connection.** A single DI scope is opened
  by a yield dependency (app- or router-level), stored on the connection
  state, and closed when the response (including a streaming body) has
  finished, or when the WebSocket disconnects.
- **R2 — Singletons belong to the container, not to a request.** Their
  cleanup lives on a container-level exit stack closed by the app
  lifespan (via the shipped lifespan helper or `container.aclose()`),
  never on a request scope. A singleton is never closed while the app
  is running.
- **R3 — FastScope adds no error surface.** Validation errors keep
  FastAPI's exact 422 shape; FastScope registers no exception handlers
  and wraps no responses.
- **R4 — Signature fidelity.** Rewritten signatures (controllers,
  `Inject`) preserve parameter names, defaults, `Annotated` metadata,
  docstrings and `__name__` semantics exactly. Dropping metadata is a
  breaking bug.
- **R5 — Service constructors are never API parameters.** Constructor
  injection resolves through the container only. FastAPI class
  dependencies (`Depends(SomeClass)`) are for param-carriers, a
  different concept, and FastScope does not conflate them.
- **R6 — Explicit operation ids.** Controllers generate
  `ClassName_method` operation ids; route names are stable across
  refactors of module layout.
- **R7 — Threadpool parity.** Blocking sync production (sync factories,
  sync callables, sync service construction) is offloaded with
  `run_in_threadpool`, mirroring FastAPI's treatment of sync
  dependencies. Async paths never leave the event loop.
- **R8 — No scoped services in background tasks.** They run after scope
  teardown. Controllers must not inject scoped services into
  `BackgroundTasks` callables; plain values may be captured.
- **R9 — One bridge for both transports.** `scope_dependency` and
  `Inject` take a single `HTTPConnection`-typed parameter (private,
  keyword-only, `_fastscope_conn`), which FastAPI injects as `Request`
  on HTTP routes and as `WebSocket` on WS routes. A missing scope
  raises a `RuntimeError` naming the missing wiring. Exceptions —
  including `WebSocketDisconnect` — propagate through the scope's exit
  stack; nothing swallows them.
- **R10 — Auth is FastAPI's.** Security schemes and the Swagger login
  form work because auth stays an ordinary dependency chain.
  `SecurityScopes` is declared inside the `Security(..., scopes=[...])`
  dependency, never as a bare endpoint parameter. FastScope never
  intercepts the security path.
- **R11 — Extras, not hard dependencies.** Features needing optional
  packages (`python-multipart` for forms, `itsdangerous` for sessions)
  follow FastAPI's extras pattern in packaging.
- **R12 — OpenAPI parity is a regression gate.** A controller app and
  its function-based equivalent must generate identical OpenAPI
  schemas; the comparison test lives in the library suite permanently.
- **R13 — Overrides bridge (decided for #12).**
  `app.dependency_overrides[ServiceType]` is honoured by `Inject` when
  the value is an instance, a no-arg callable returning an instance, or
  a no-arg callable class. Overrides whose callables declare their own
  FastAPI parameters are *not* solvable by the bridge — those use the
  wrapper-key override (native FastAPI) or `container.override(...)`.
  Interface (ABC/Protocol) keys behave identically to concrete keys.
- **R14 — Mounts and middleware are outside the scope.** Mounted
  sub-apps need their own container and scope dependency. Middleware
  runs before routing and cannot resolve scoped services; it may only
  read the raw ASGI scope / app state.
- **R15 — Captive dependencies are registration-time errors.** A
  singleton may not depend (transitively) on a scoped service; the
  container rejects it at resolve time with a dedicated error type, as
  in the validated spike design.

## 3. Architecture commitments for the implementation

- Pure Python, `src/` layout, fully type-annotated public API
  (`py.typed`), PEP 8 enforced by ruff in CI, mypy over `src/fastscope`.
- Module boundaries: `container` (registration + lifetimes), `scope`
  (resolution), `classification` (dependency forms), `bridge` (FastAPI
  integration: scope dependency, `Inject`, lifespan helper),
  `controllers` (class routing), `errors` (dedicated exception types).
  The spike module `fastscope.di` remains as a compatibility re-export.
- Design patterns in use: Registry (service collection), Strategy
  (per-`Kind` producers), Factory (`Inject` wrapper generation),
  Unit-of-Work scope (per-request `Scope` with LIFO cleanup).

## 4. Verified version floor

The full suite (library + spikes) passes on FastAPI **0.121.0** and on
the latest (0.168.3 at time of writing); it fails on 0.118 because
`Depends(scope=...)` does not exist there. `pyproject.toml` therefore
requires `fastapi>=0.121`, and CI pins a 0.121.0 leg next to latest.

## Addendum (tickets #15/#16): annotation caveat — fixed

Endpoint annotations that embed `Depends(Inject(T, box))` referencing
a closure-local container must be evaluated eagerly: under
`from __future__ import annotations`, postponed annotations are
resolved by FastAPI against module globals, the closure variable is
invisible, and the parameter silently degrades into a query/body
field (422).

**Fix (#16):** `Inject(T)` — the container argument is now optional.
Without it, the wrapper resolves through the scope already open on
the connection (the scope knows its container), so the annotation
references only module-level names and works under postponed
annotations, on HTTP and WebSocket routes alike. When a container
*is* passed and the open scope belongs to a different container,
resolution raises a clear `ResolutionError` instead of silently
resolving from the wrong container. The eager-evaluation caveat
remains only for the explicit-container form with closure-local
containers; module-level containers are unaffected either way.
Pinned by `tests/test_future_annotations.py` (a module that uses the
future import on purpose) and the #15 showcase suite.

**Extension (#18):** the same postponed-annotation problem existed
one layer down — the resolver read raw `inspect.signature`
annotations, so *constructor* injection failed for any service class
defined in a module using the future import (annotations arrive as
strings), and forward references between module-level classes could
not be keyed. The resolver now evaluates annotations with
`typing.get_type_hints` (`classification.resolved_params`, used by
constructor, `__call__`, function and factory production), falling
back to raw annotations when hints cannot be resolved (names local
to a closure). Pinned by `tests/test_standalone.py`, which uses the
future import throughout, including a module-level circular graph
now correctly reported as `CircularDependencyError`.
