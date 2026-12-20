# Spike #14 — Docs generation, Swagger OAuth2 login & remaining surface

Evidence: `test_08_docs_generation.py` (10 tests) +
`test_09_remaining_features.py` (10 tests), FastAPI 0.168.3.

## Docs generation & the Swagger login form

| Behaviour | Class | Notes |
|---|---|---|
| **OAuth2 password flow in Swagger UI, end-to-end** | direct | Verified the whole chain the *Authorize* button performs: scheme declared in `components.securitySchemes` (`flows.password.tokenUrl` + scopes), the protected operation references it, `/docs` serves Swagger UI wired to the OAuth2 redirect, `/docs/oauth2-redirect` answers 200, the token endpoint accepts the **form-encoded** `OAuth2PasswordRequestForm` (username/password/grant_type/scope — JSON instead → 422), and the issued token authorizes the endpoint. Nothing in this chain touches handler style: class controllers get the login form for free **as long as the security dependency is an ordinary FastAPI dependency** (see the SecurityScopes rule in spike #4). |
| HTTP Basic / API key schemes | direct | Both appear in `securitySchemes` with correct `type`/`scheme`/`in`; Basic answers 401 with `WWW-Authenticate: Basic`. |
| Tags metadata, summary/description/deprecated, response_description | direct | All land in the schema; description defaults to the handler **docstring** — for controller methods, the method docstring. Signature rewriting must not strip docstrings. |
| Additional `responses={...}` with error models | direct | Error model becomes a component schema referenced by `$ref`. |
| Examples (Field, model config, `Body(examples=...)`) | direct | Field/model examples land in component schemas; `Body(examples=...)` lands on the request body's **schema node** in this version. |
| Callbacks & webhooks | direct | Callbacks attach to the operation; `app.webhooks` routes appear under the top-level `webhooks` key. Controllers must pass `callbacks=` through untouched. |
| `root_path` | direct | Surfaces as `servers: [{url: root_path}]` in the schema. |
| Custom `app.openapi` override | direct | The documented override pattern (build with `get_openapi`, mutate, assign) is served verbatim — FastScope must never replace the app's openapi callable. |
| Disabling docs (`docs_url=None` etc.) | direct | All three endpoints 404 while routes keep working. |
| Parameter models (`Annotated[Model, Query()]`) | direct | Model fields expand into individual OpenAPI parameters and parse as a group. Relevant to controllers: constructor param objects for *API* params can use this — distinct from service injection. |

## Remaining runtime surface

| Behaviour | Class | Notes |
|---|---|---|
| All HTTP methods (GET/PUT/PATCH/DELETE/POST/OPTIONS) | direct | Method decorators are uniform; controller decorators map 1:1. |
| StaticFiles mount | direct | Serves files, 404s missing ones; a mount, so spike #7's isolation rules apply. |
| FileResponse | direct | Streams the file with `content-disposition: attachment` when `filename=` is set. |
| GZipMiddleware | direct | Compresses on the wire when the client accepts gzip (verified on raw bytes). |
| TrustedHostMiddleware | direct | Unknown Host → 400 before routing. |
| HTTPSRedirectMiddleware | direct | 307 to the https URL. |
| SessionMiddleware | **adapter** | Needs the optional **`itsdangerous`** package (second optional-dependency data point after `python-multipart`). Cookie roundtrip verified. |
| `include_in_schema=False` | direct | Route works, absent from OpenAPI — controllers should expose it per method. |
| **FastScope scope over WebSocket** | **conflict** | **Known gap, pinned by test:** app-level dependencies *do* run for WS routes, but FastAPI does not inject `Request`-typed params there — and both `scope_dependency` and the `Inject` wrapper declare `request: Request`, so the connection dies with `TypeError`. A `WebSocket`-keyed variant over the same scope state works (verified). **Fix for #9/#11: transport-aware wrappers — Request for HTTP, WebSocket for WS — over one scope implementation.** |

## Points for the contract (#8)

1. The Swagger OAuth2 login form is a hard requirement and it is free —
   provided auth stays an ordinary FastAPI dependency chain and
   FastScope never intercepts the security dependency path.
2. Optional-dependency pattern is now confirmed twice (multipart,
   itsdangerous): FastScope's packaging (#13) should mirror FastAPI's
   own extras approach instead of hard-depending on them.
3. Docstrings are API documentation: controller registration must
   preserve `__doc__`, `__name__` and signature metadata of methods.
4. WebSocket support requires transport-aware scope/Inject wrappers;
   without them FastScope is HTTP-only — #11 must not claim WS support
   until the pinned gap test flips.

## Resolution for the WebSocket gap (Opus consultation, 2026-12-20)

Consulted Claude Opus (Claude Code) on the WS conflict; its core claim was
**verified empirically** before adoption: FastAPI injects parameters
annotated `starlette.requests.HTTPConnection` — the shared base class of
`Request` and `WebSocket` — on **both** transports (probe: HTTP route
received a `Request`, WS route received a `WebSocket`, and `conn.state`
set by the app-level dependency was visible in both handlers).

**Adopted design (for #9, noted on the issue):**

1. `scope_dependency` and the `Inject` wrapper declare ONE parameter
   typed `HTTPConnection` instead of `Request`. No transport detection,
   no paired wrappers; `Inject(Svc, box)` stays the single user API.
2. The connection parameter gets a private keyword-only name
   (`_fastscope_conn`) so it can never collide with a target parameter
   named `request`, and it never appears in OpenAPI.
3. WS wiring stays app-level: FastAPI's WS dependency stacks wrap the
   whole handler call, so the scope lives for the entire connection and
   closes on disconnect; the exception (incl. `WebSocketDisconnect`)
   propagates through the yield into `Scope.__aexit__` — never swallow it.
4. Missing scope must raise a clear `RuntimeError` naming the missing
   `Depends(scope_dependency(box))`, not an `AttributeError` on state.
5. Hardening: memoize the scope callable on the container and let the
   Inject wrapper declare it as a sub-dependency (`Depends(...)`), so
   resolution does not depend on app-level solving order.
6. Caveats to document: a target `__call__` that itself declares
   `request: Request` still breaks over WS (detect and warn in Inject);
   `Body` params are unsatisfiable over WS; scoped services live for the
   whole WS connection (a per-message sub-scope may come later).
7. The pinned gap test flips to a passing test; add Opus's pin list:
   mixed HTTP+WS app, WS query-param validation closing the scope,
   disconnect cleanup (caught and uncaught), OpenAPI snapshot without
   `_fastscope_conn`, overrides on a WS Inject wrapper.
