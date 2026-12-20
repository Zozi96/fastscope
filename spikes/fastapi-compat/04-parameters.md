# Spike #4 — Parameters & validation

Evidence: `test_04_parameters.py` (9 tests, FastAPI 0.168.3).

| Behaviour | Class | Notes |
|---|---|---|
| All param sources in one handler (Path/Query/Header/Cookie/Body) | direct | Compose freely via `Annotated`; header names normalise (`x_token` ↔ `x-token`). Nothing changes when the handler is a controller method — the signature is the contract. |
| 422 error shape | direct | `{detail: [{loc, msg, type, input}]}`; `loc` starts with the source (`path`, `body`, `query`...). FastScope must never wrap or re-map validation errors — users and clients depend on this shape. |
| Pydantic body models | direct | Defaults fill in, coercion errors point at `["body", <field>]`. Controllers inherit this untouched by returning/accepting models as usual. |
| Form + File/UploadFile | **adapter** | Requires the optional **`python-multipart`** package — without it FastAPI raises at route registration. FastScope should either depend on it or document it; silently missing forms are a footgun. (Added to fastscope dev extras in this spike.) |
| `Request` inside a class dependency's `__init__` | direct | Special params are honoured in class-dep constructors (path read from `request.url`). Same for headers as constructor params — but remember spike #3: that makes them *API* params, so this suits param-carriers, not services. |
| `SecurityScopes` injection | **adapter** | Only populated when declared **inside a dependency used via `Security(..., scopes=[...])`**; declaring it on the endpoint itself yields `[]`. Auth services built with FastScope must follow the nested pattern — the contract should state it. |
| WebSocket query params | direct | `Query(...)` works on WS handlers; scope/DI behaviour mirrors HTTP. |
| Params on FastScope callable-class deps (`Inject`) | direct | The generated wrapper re-declares the `__call__` params, so `Query(0)` on a callable class reaches both the request parsing *and* OpenAPI (`minimum` documented). This is the load-bearing trick of the Inject bridge — regression-test it forever. |
| `Annotated` constraint metadata | direct | `ge=`, `description=` survive to runtime validation and to OpenAPI. Signature rewriting in controllers must preserve `Annotated` metadata verbatim — dropping it silently changes the API. |

## Points for the contract (#8)

1. Validation errors are FastAPI's, byte-for-byte; FastScope adds none of
   its own to the request path.
2. Signature rewriting (controllers, Inject) must preserve `Annotated`
   metadata and defaults exactly.
3. `python-multipart`: decide — hard dependency or documented extra —
   before #13 packaging.
4. SecurityScopes pattern for auth services: scopes live on the
   `Security(...)` dependency, never as bare endpoint params.
