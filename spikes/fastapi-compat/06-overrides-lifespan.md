# Spike #6 — Overrides, testing & lifespan

Evidence: `test_06_overrides_lifespan.py` (7 tests, FastAPI 0.168.3).

| Behaviour | Class | Notes |
|---|---|---|
| `dependency_overrides` on a native dependency | direct | Keyed by the exact callable; replaces it everywhere, including as a sub-dependency — the overridden original never executes. |
| Overriding the `Inject` wrapper itself | direct | Works if the user kept a reference to the wrapper object (`app.dependency_overrides[inject] = ...`). But every `Inject(...)` call creates a *new* wrapper, so this is only usable when the wrapper is stored — not an ergonomic test story. |
| Overriding by service **type** | **conflict** | `dependency_overrides[RealSvc] = fake` changes **nothing**: the container resolves by type internally and FastAPI never sees the type as a callable. This is the single biggest testability gap — ticket #12 must bridge it (e.g. Inject wrappers that consult `app.dependency_overrides` for their target type before resolving). |
| TestClient without context manager | direct | Requests work, but **lifespan does not run** — anything stored by lifespan startup (containers, warmed singletons) is absent. Tests for FastScope apps must use `with TestClient(app)`. |
| Lifespan-warmed singleton (root scope pattern) | **adapter** | Viable pattern with today's container: the lifespan owns a root `Scope`, warms singletons through it, and their cleanup lands on the root stack → closed at shutdown, shared across all requests, never closed mid-flight. FastScope should ship this as the standard integration (`lifespan` helper) rather than leaving users to discover it. |
| Singleton first resolved inside a request | **conflict** | **Known gap, pinned by test:** its cleanup registers on that request's stack, so it is closed when request 1 ends — yet the closed instance keeps being served on request 2+. Fix belongs to ticket #9: singleton cleanup must live on a container-level stack owned by the app lifespan, never on a request scope. |
| `on_event` startup/shutdown | — | Not tested: deprecated in favour of lifespan; the contract should standardise on lifespan only. |

## Points for the contract (#8)

1. Ticket #12 owns the overrides bridge: overriding by service type must
   work, or FastScope fails FastAPI's testability expectations.
2. Ticket #9 owns the singleton-stack fix: container-level exit stack,
   closed by the lifespan; request scopes never close singletons.
3. The supported app wiring is: container created outside the app,
   lifespan helper warms/closes it, scope dependency per request.
   Document `with TestClient(app)` as required in tests.
