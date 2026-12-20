# Spike #2 — Routing & class controllers

Evidence: `test_02_routing.py` (12 tests, FastAPI 0.168.3). Classification:
**direct** = works as-is · **adapter** = FastScope must add a thin layer ·
**conflict** = cannot be had both ways, contract must decide.

| Behaviour | Class | Notes |
|---|---|---|
| `include_router` nesting, prefix + tags composition | direct | Prefixes concatenate (`/api` + `/v1` + `/items`); tags merge. Controllers can map 1 class → 1 `APIRouter`. |
| Router-level `dependencies=[...]` | direct | Run for every included route — viable hook for opening the FastScope request scope per router instead of app-wide. |
| Path converters (`:path`, UUID, Enum, float) | direct | Driven by type annotations; nothing class-specific. Invalid enum/float → 422 before the handler. |
| Route order, first match wins | direct | `/things/me` beats `/things/{name}` only if registered first — controller method order = registration order must be deterministic (class body order). |
| Trailing-slash redirect | direct | `/slash` → 307 to `/slash/` when only the slashed route exists. |
| HEAD / OPTIONS on a GET route | **adapter** | **Neither is auto-answered (both 405)** in this version. OPTIONS appears only via CORS middleware or an explicit route; HEAD needs an explicit registration. Controllers must not promise either. |
| Bound method as handler | direct | `app.get(...)(instance.method)`: params and OpenAPI are taken from the bound signature (`self` already excluded by binding). Sync and async methods both work. |
| Unbound class function as handler | **conflict** | Registering `Ctrl.show` without an instance makes FastAPI demand `self` as a query parameter (422 at runtime). This is *why* controllers need bound instances or signature rewriting — never register raw class functions. |
| WebSocket routes + `Depends` | direct | WS dependencies resolve like HTTP ones; the FastScope scope dependency must also work over the WS lifecycle (scope opens on connect, closes on disconnect). |
| Custom `APIRoute` subclass (`route_class=`) | direct | Sees every request of its router; composable with controllers since controllers produce ordinary routes. |
| `url_path_for` / route names | direct | Names come from the decorator/`name=`; controllers should derive stable names from class+method. |
| FastScope `Inject` behind nested `include_router` | direct | App-level scope dependency + `Inject` resolve correctly through two levels of router inclusion and prefixes. |

## Points for the contract (#8)

1. One controller class → one `APIRouter`; registration order follows class
   body order so route precedence is predictable.
2. Handlers are always **bound methods** (or signature-rewritten callables);
   raw class functions are forbidden.
3. No implicit HEAD/OPTIONS promises in controller docs or defaults.
4. The DI scope dependency can be attached per-router, not only app-wide.
