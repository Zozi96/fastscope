# Spike #5 — Responses & OpenAPI

Evidence: `test_05_responses_openapi.py` (8 tests, FastAPI 0.168.3).

| Behaviour | Class | Notes |
|---|---|---|
| `response_model` field filtering | direct | Extra fields on the returned object (`secret_cost`) are stripped. Works identically for values produced by injected services — filtering happens after the handler returns. |
| `status_code`, return-annotation inference | direct | Annotation `-> ItemOut` becomes the response model and OpenAPI schema; explicit `status_code=201` appears in `responses`. |
| Response classes (PlainText/HTML/Redirect/JSONResponse) | direct | Returning a `Response` bypasses `response_model` serialisation entirely — controllers keep this escape hatch as-is. |
| Background tasks | direct | `BackgroundTasks` param works in any handler; tasks run after the response (TestClient runs them before returning). No interaction with the DI scope: tasks execute **after** request-scope teardown, so a background task must never receive a scoped service — the contract should forbid or snapshot it. |
| Streaming responses | direct | `StreamingResponse` over sync or async iterables; see spike #3 for what this implies about scope lifetime (scope outlives the body). |
| **OpenAPI: function handlers vs bound-method handlers** | direct | **Identical schemas** (`app.openapi()` dicts equal: paths, parameters, responses, component models) when routes are registered with the same path/options. Class controllers built on bound methods cost nothing in API surface. |
| `/docs`, `/redoc`, `/openapi.json` | direct | Served by the app regardless of handler style. |
| `operationId` derivation | **adapter** | Derived from the callable's `__name__` (+ route). For controllers that is the **method name** — two controllers with a `read` method on different paths produce distinct ids only because the path differs; FastScope should generate explicit, stable operation ids (e.g. `UsersController_read`) to avoid collisions and renames breaking generated clients. |

## Points for the contract (#8)

1. Controllers are bound methods under the hood → OpenAPI parity is free;
   keep a schema-equality regression test (function app vs controller app)
   in the library suite permanently.
2. Background tasks run after scope teardown: injecting scoped services
   into background tasks is forbidden (or must capture plain values).
3. Generate explicit operation ids from controller + method names.
