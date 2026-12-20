"""Integration suite for the showcase API (ticket #15): one realistic
application, exercised end-to-end — auth, DI lifetimes, CRUD, upload,
background tasks, WebSocket, lifespan, and the full Swagger surface.
"""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "examples"))

from showcase_api import AuditLog, create_app  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture()
def client():
    app, box = create_app()
    with TestClient(app) as c:
        yield c, box


def login(
    client: TestClient, username: str = "zozi", scope: str = "read write"
) -> str:
    r = client.post(
        "/auth/token",
        data={
            "username": username,
            "password": "secret",
            "grant_type": "password",
            "scope": scope,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# -- auth -----------------------------------------------------------------


def test_swagger_login_flow_end_to_end(client) -> None:
    c, _ = client
    token = login(c)
    r = c.get("/items", headers=auth(token))
    assert r.status_code == 200 and r.json() == []
    created = c.post(
        "/items", json={"name": "widget", "price": 9.5}, headers=auth(token)
    )
    assert created.status_code == 201
    assert created.json() == {"id": 1, "name": "widget", "price": 9.5}
    assert c.get("/items", headers=auth(token)).json() == [
        {"id": 1, "name": "widget", "price": 9.5}
    ]


def test_login_wrong_password_401(client) -> None:
    c, _ = client
    r = c.post("/auth/token", data={"username": "zozi", "password": "wrong"})
    assert r.status_code == 401


def test_missing_token_401_and_bad_token_401(client) -> None:
    c, _ = client
    assert c.get("/items").status_code == 401
    assert c.get("/items", headers=auth("tok-nope")).status_code == 401


def test_scope_enforcement_reader_cannot_write(client) -> None:
    c, _ = client
    reader = login(c, "reader", scope="read")
    assert c.get("/items", headers=auth(reader)).status_code == 200
    denied = c.post(
        "/items", json={"name": "x", "price": 1.0}, headers=auth(reader)
    )
    assert denied.status_code == 403


def test_token_endpoint_rejects_json_body(client) -> None:
    c, _ = client
    r = c.post("/auth/token", json={"username": "zozi", "password": "secret"})
    assert r.status_code == 422  # the Swagger form is form-encoded


# -- CRUD + domain behaviour -------------------------------------------------


def test_crud_and_domain_404_shape(client) -> None:
    c, _ = client
    token = login(c)
    c.post("/items", json={"name": "a", "price": 1.0}, headers=auth(token))
    got = c.get("/items/1", headers=auth(token))
    assert got.status_code == 200  # read_item needs no explicit scope
    missing = c.get("/items/99", headers=auth(token))
    assert missing.status_code == 404
    assert missing.json() == {"error": "item_not_found", "item_id": 99}
    assert c.delete("/items/1", headers=auth(token)).status_code == 204
    assert c.delete("/items/1", headers=auth(token)).status_code == 404


def test_validation_422_and_pagination(client) -> None:
    c, _ = client
    token = login(c)
    bad = c.post(
        "/items", json={"name": "a", "price": -1}, headers=auth(token)
    )
    assert bad.status_code == 422
    assert bad.json()["detail"][0]["loc"] == ["body", "price"]
    for i in range(3):
        c.post(
            "/items", json={"name": f"n{i}", "price": 1.0}, headers=auth(token)
        )
    page = c.get("/items?page=2&size=2", headers=auth(token))
    assert len(page.json()) == 1
    assert c.get("/items?page=0", headers=auth(token)).status_code == 422


def test_background_task_and_session_lifecycle(client) -> None:
    c, box = client
    token = login(c)
    c.post("/items", json={"name": "a", "price": 1.0}, headers=auth(token))
    audit = box.singletons[AuditLog]
    assert "item:created:1:zozi" in audit.entries  # background task ran
    assert "session:open" in audit.entries
    assert "session:close" in audit.entries  # scoped CM cleaned up


def test_file_upload(client) -> None:
    c, _ = client
    token = login(c)
    c.post("/items", json={"name": "a", "price": 1.0}, headers=auth(token))
    r = c.post(
        "/items/1/photo",
        headers=auth(token),
        files={"photo": ("p.png", b"\x89PNG1234", "image/png")},
    )
    assert r.json() == {"item_id": 1, "filename": "p.png", "bytes": 8}


# -- lifetimes over HTTP -----------------------------------------------------


def test_lifetimes_endpoint(client) -> None:
    c, _ = client
    r = c.get("/diag/lifetimes")
    body = r.json()
    assert body["app"] == "FastScope Showcase"  # instance registration
    assert body["transient_differ"] is True  # transient semantics
    assert body["audit_is_singleton"] is True


def test_health_uses_instance_registration(client) -> None:
    c, _ = client
    assert c.get("/health").json() == {
        "status": "ok",
        "app": "FastScope Showcase",
    }


def test_lifespan_closes_singletons_at_shutdown() -> None:
    app, box = create_app()
    audit_holder = {}
    with TestClient(app) as c:
        token = login(c)
        c.post(
            "/items", json={"name": "a", "price": 1.0}, headers=auth(token)
        )  # resolves the AuditLog singleton
        audit_holder["audit"] = box.singletons[AuditLog]
        assert audit_holder["audit"].closed is False
    assert audit_holder["audit"].closed is True


# -- websocket


def test_websocket_controller(client) -> None:
    c, _ = client
    with c.websocket_connect("/chat/ws") as ws:
        assert ws.receive_text() == "hello from clock:system"


# -- Swagger / OpenAPI surface evaluation -------------------------------------


def test_openapi_surface_complete(client) -> None:
    c, _ = client
    spec = c.get("/openapi.json").json()
    assert spec["info"]["title"] == "FastScope Showcase"

    expected_paths = {
        "/auth/token",
        "/health",
        "/items",
        "/items/{item_id}",
        "/items/{item_id}/photo",
        "/diag/lifetimes",
        "/diag/legacy",
    }
    assert expected_paths <= set(spec["paths"])

    # Security scheme for the Swagger login form.
    scheme = spec["components"]["securitySchemes"]["OAuth2PasswordBearer"]
    assert scheme["type"] == "oauth2"
    flow = scheme["flows"]["password"]
    assert flow["tokenUrl"] == "/auth/token"
    assert set(flow["scopes"]) == {"read", "write"}

    # Every operation: controller-style operation ids + security on items.
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            if method == "parameters":
                continue
            assert "operationId" in op, (path, method)
    items_get = spec["paths"]["/items"]["get"]
    assert items_get["operationId"] == "ItemsController_list_items"
    assert items_get["security"] == [{"OAuth2PasswordBearer": ["read"]}]
    items_post = spec["paths"]["/items"]["post"]
    assert items_post["security"] == [{"OAuth2PasswordBearer": ["write"]}]
    assert "201" in items_post["responses"]

    # Models, examples, tags, deprecation.
    item_in = spec["components"]["schemas"]["ItemIn"]
    assert item_in["properties"]["name"]["examples"] == ["widget"]
    assert {t["name"] for t in spec["tags"]} >= {"items", "auth", "diag"}
    assert spec["paths"]["/diag/legacy"]["get"]["deprecated"] is True

    # Docs pages themselves.
    assert c.get("/docs").status_code == 200
    assert "oauth2-redirect" in c.get("/docs").text
    assert c.get("/docs/oauth2-redirect").status_code == 200
    assert c.get("/redoc").status_code == 200
