# Compatibility

FastScope was built compatibility-first: before any implementation,
the full FastAPI surface was spiked against the real framework, and
the results were frozen into an integration contract (rules R1–R15)
in the repository's
[COMPAT.md](https://github.com/Zozi96/fastscope/blob/main/COMPAT.md).
Every rule is pinned by tests; the summary below is the contract's
headline.

## Requirements

- **FastAPI ≥ 0.121** (bisected: the suite fails on 0.118, which lacks
  `Depends(scope=...)`; passes on 0.121 and on the latest release).
- **Python ≥ 3.11.**
- Optional dependencies stay optional, following FastAPI's own
  pattern: form/file endpoints need `python-multipart`
  (`fastscope[forms]`), sessions need `itsdangerous`
  (`fastscope[sessions]`).

## What is verified end-to-end

- Routing: bound-method handlers, route order, all HTTP methods,
  mounted sub-apps (isolated DI worlds — a mounted app needs its own
  container and scope dependency).
- Parameters & validation: `Annotated` metadata, parameter models,
  Form/File, the untouched FastAPI 422 shape.
- Responses & OpenAPI: response-model filtering, status codes,
  streaming (scope teardown happens after the body, for both
  `scope="function"` and `scope="request"`), examples, callbacks,
  webhooks, `root_path`, custom `openapi()` overrides.
- Docs generation: Swagger UI, the **OAuth2 password login form**
  working end-to-end (scheme → Authorize form → redirect → token
  endpoint), ReDoc, tags, summaries from docstrings, deprecation.
- Cross-cutting: lifespan, `BaseHTTPMiddleware` (the scope survives
  it), GZip/TrustedHost/HTTPSRedirect/Session middleware, exception
  propagation into yield dependencies, background tasks (which run
  after scope teardown).
- Controllers produce OpenAPI **identical** to function-based apps
  (modulo explicit operation ids) — a permanent regression test.

## Known boundaries

- `HEAD`/`OPTIONS` are not auto-answered on `GET` routes (405) — that
  is FastAPI/Starlette behaviour, unchanged by FastScope.
- Type-keyed `dependency_overrides` reach the container through the
  `Inject` bridge with instance / no-arg-callable values; overrides
  whose callables declare their own FastAPI parameters need a
  container override instead (rule R13).
- Middleware cannot resolve scoped services; the scope opens at the
  dependency layer (rule R14).
- The annotation caveat for `Inject(T, box)` under
  `from __future__ import annotations` — use `Inject(T)` there
  (see [Dependency forms](dependencies.md)).
