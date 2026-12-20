# Spike #7 — Cross-cutting concerns

Evidence: `test_07_crosscutting.py` (9 tests, FastAPI 0.168.3).

| Behaviour | Class | Notes |
|---|---|---|
| Pure ASGI middleware | direct | Wraps the whole app; execution order is **reverse of registration** (last added runs closest to the app first). Header mutation on `http.response.start` works. Middleware sits *outside* routing/DI — it cannot see resolved services, only the raw scope. |
| `BaseHTTPMiddleware` + FastScope scope | direct | **Verified:** `request.state` (where the DI scope lives) survives `BaseHTTPMiddleware`'s downstream request rebuild — scoped resolution works behind it. (BHM's known costs — streaming/background quirks — are Starlette's, not FastScope's.) |
| Custom exception handlers (domain exceptions) | direct | Handler receives the exception and shapes the response; nothing about class controllers changes this. |
| Overriding the `HTTPException` handler | direct | Full control of error bodies is the user's. |
| Replacing the `RequestValidationError` handler | **adapter** | Possible, but it changes the 422 shape clients depend on (spike #4). FastScope must never do this itself; the contract should also warn users that replacing it voids the shape guarantee. |
| Exception inside a dependency after a scoped service was created | direct | **Verified:** the domain handler answers 409 *and* the scoped resource's cleanup still runs — the scope's exit stack unwinds on dependency failure, not only on handler success. |
| CORS | direct | Preflight is answered by the middleware (this is where OPTIONS comes from — cf. spike #2's 405 finding); allow-origin echoes on normal responses. No DI interaction. |
| Mounted sub-applications | **adapter** | A mounted FastAPI app is fully isolated: own routes, own OpenAPI under the mount path, and the **main app's dependencies do NOT run for it** — so a main-app FastScope scope dependency does **not** cover mounted sub-apps. Each mounted app needs its own scope dependency (and typically its own container). The contract must state this explicitly; it is the easiest integration mistake to make. |
| Custom `APIRoute` | direct | Covered in spike #2: composes with controllers unchanged. |

## Points for the contract (#8)

1. Mounted sub-apps are separate DI worlds: own scope dependency, own
   container. Never imply app-level wiring crosses a mount.
2. Middleware cannot access scoped services (it runs before routing);
   anything middleware needs must come from the raw ASGI scope or app
   state — document it, don't fake it.
3. Scope cleanup is guaranteed on dependency/handler exceptions, not
   just on success — keep the pinned test as a permanent regression.
