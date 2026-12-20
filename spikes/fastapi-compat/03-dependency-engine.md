# Spike #3 — FastAPI dependency engine

Evidence: `test_03_dependency_engine.py` (12 tests, FastAPI 0.168.3).

| Behaviour | Class | Notes |
|---|---|---|
| Per-request dependency cache | direct | Same `Depends` callable (incl. via a sub-dependency) executes **once per request**; handler and sub-dep receive the identical value. FastScope scoped lifetime has exactly these semantics — naming collision to respect: FastAPI "cached dependency" ≈ FastScope "scoped". |
| Cache is per-request only | direct | Next request re-executes. No cross-request caching exists in FastAPI — singletons are FastScope-only territory. |
| `use_cache=False` | direct | Re-executes per injection point within the same request. FastScope transient ≈ this, except transient also applies inside the container graph, where FastAPI has no graph. |
| Yield dep open during handler, closed after | direct | Order open → handler → close. Exceptions raised in the handler are **thrown into** the generator dep (it can observe/re-raise) — FastScope cleanup must likewise propagate handler exceptions into scoped `__aexit__`/generators. |
| `scope="function"` vs `scope="request"` teardown | **adapter** | **Surprise:** on 0.168.3 both stacks stay open for the *entire* response including streaming body, and the function stack closes *last*: `fn-open, req-open, stream-start, stream-end, req-close, fn-close`. The documented timing distinction does not materialise for streaming responses here. FastScope's scope must hang off the same whole-response exit stack; do not design around an "early function-scope close". |
| Sync dependency execution | **adapter** | Sync deps run in a **threadpool** (different thread than the event loop); sync handlers too. A pure-Python resolver that calls blocking sync factories inline on the loop would diverge — FastScope must offload sync resolution the same way (already a DESIGN.md open point; now confirmed mandatory). |
| Class as dependency (`Depends()` + class) | direct | FastAPI uses the `__init__` signature as the parameter set. Constructor params become query params by default — FastScope constructor injection must *not* reuse this for services (it would leak service wiring into the API surface); it is only correct for param-carrier classes. |
| Callable instance as dependency | direct | `Depends(instance)` uses the `__call__` signature — the same trick FastScope's `Inject` wrapper generation relies on. |
| Security dependencies | direct | `OAuth2PasswordBearer` is an ordinary callable dependency (401 when the header is missing). Security schemes compose as sub-dependencies with no special engine path. |
| Sub-dependency chains + `Request` at any depth | direct | Leaf deps can declare `Request` and see headers; chains compose transitively. FastScope's scope object travels via `request.state` and is reachable at any depth the same way. |

## Points for the contract (#8)

1. FastScope **scoped** lifetime := FastAPI's per-request cache semantics;
   align names and behaviour so users are never surprised.
2. Scoped cleanup rides FastAPI's whole-response exit-stack lifetime —
   a scoped DB session is guaranteed open while a streaming body is
   still being produced.
3. Handler exceptions must be thrown into scoped generators/CMs, matching
   FastAPI yield-dep semantics.
4. Sync factories/handlers are threadpool-offloaded by FastAPI; the
   FastScope resolver must offload blocking sync resolution identically.
5. Never expose service constructors as FastAPI class dependencies —
   `__init__` params would become API parameters.
