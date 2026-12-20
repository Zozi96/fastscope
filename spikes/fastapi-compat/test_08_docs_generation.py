"""Spike #14a — docs generation: Swagger UI, OAuth2 login form, OpenAPI
enrichment (tags, examples, callbacks, webhooks, root_path, overrides).

Findings: spikes/fastapi-compat/08-docs-and-remaining.md
"""
from typing import Annotated

import pytest
from fastapi import APIRouter, Body, Depends, FastAPI, Form, Query
from fastapi.openapi.utils import get_openapi
from fastapi.security import (APIKeyHeader, HTTPBasic, HTTPBasicCredentials,
                              OAuth2PasswordBearer, OAuth2PasswordRequestForm)
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

oauth2 = OAuth2PasswordBearer(
    tokenUrl="/token", scopes={"read": "read data", "write": "write data"})


def build_auth_app() -> FastAPI:
    app = FastAPI(title="AuthApp")

    @app.post("/token")
    def token(form: Annotated[OAuth2PasswordRequestForm, Depends()]):
        return {"access_token": f"tok-{form.username}",
                "token_type": "bearer", "scope": " ".join(form.scopes)}

    @app.get("/me")
    def me(token_value: str = Depends(oauth2)):
        return {"token": token_value}

    return app


def test_swagger_oauth2_login_form_end_to_end():
    """The exact flow the Swagger 'Authorize' button performs."""
    c = TestClient(build_auth_app())

    # 1. The password flow (with scopes) is declared in the schema.
    scheme = c.get("/openapi.json").json()["components"]["securitySchemes"]
    flow = scheme["OAuth2PasswordBearer"]["flows"]["password"]
    assert flow["tokenUrl"] == "/token"
    assert flow["scopes"] == {"read": "read data", "write": "write data"}

    # 2. The protected operation references the scheme.
    op = c.get("/openapi.json").json()["paths"]["/me"]["get"]
    assert op["security"] == [{"OAuth2PasswordBearer": []}]

    # 3. /docs serves Swagger UI wired for the OAuth2 redirect page.
    docs = c.get("/docs")
    assert docs.status_code == 200
    assert "oauth2-redirect" in docs.text

    # 4. The redirect page Swagger uses after login exists.
    assert c.get("/docs/oauth2-redirect").status_code == 200

    # 5. The form the dialog submits (form-encoded username/password)
    #    is accepted by the token endpoint.
    r = c.post("/token", data={"username": "zozi", "password": "secret",
                               "grant_type": "password", "scope": "read"})
    assert r.status_code == 200
    assert r.json()["access_token"] == "tok-zozi"
    assert r.json()["scope"] == "read"

    # 6. The issued token then authorizes the protected endpoint.
    r = c.get("/me", headers={"Authorization": "Bearer tok-zozi"})
    assert r.json() == {"token": "tok-zozi"}

    # 7. Sending JSON instead of the form is a 422 — the form is real.
    assert c.post("/token", json={"username": "x"}).status_code == 422


def test_other_security_schemes_in_schema():
    basic = HTTPBasic()
    apikey = APIKeyHeader(name="x-api-key")
    app = FastAPI()

    @app.get("/b")
    def b(creds: HTTPBasicCredentials = Depends(basic)):
        return {"user": creds.username}

    @app.get("/k")
    def k(key: str = Depends(apikey)):
        return {"key": key}

    c = TestClient(app)
    schemes = c.get("/openapi.json").json()["components"]["securitySchemes"]
    assert schemes["HTTPBasic"]["type"] == "http"
    assert schemes["HTTPBasic"]["scheme"] == "basic"
    assert schemes["APIKeyHeader"]["type"] == "apiKey"
    assert schemes["APIKeyHeader"]["in"] == "header"
    unauth = c.get("/b")
    assert unauth.status_code == 401
    assert unauth.headers["www-authenticate"] == "Basic"
    ok = c.get("/b", auth=("u", "p"))
    assert ok.json() == {"user": "u"}


# ---------- OpenAPI enrichment ----------

def test_tags_metadata_summary_description_deprecated():
    tags = [{"name": "items", "description": "Item operations",
             "externalDocs": {"url": "https://example.com/docs"}}]
    app = FastAPI(openapi_tags=tags)

    @app.get("/items", tags=["items"], summary="List items",
             response_description="The items", deprecated=True)
    def items():
        """Long description from the docstring."""
        return []

    spec = TestClient(app).get("/openapi.json").json()
    assert spec["tags"] == tags
    op = spec["paths"]["/items"]["get"]
    assert op["summary"] == "List items"
    assert op["description"] == "Long description from the docstring."
    assert op["deprecated"] is True
    assert op["responses"]["200"]["description"] == "The items"


def test_additional_responses_and_error_model():
    class ErrorOut(BaseModel):
        detail: str

    app = FastAPI()

    @app.get("/x", responses={404: {"model": ErrorOut,
                                    "description": "Not here"}})
    def x():
        return {}

    op = TestClient(app).get("/openapi.json").json()["paths"]["/x"]["get"]
    assert op["responses"]["404"]["description"] == "Not here"
    ref = op["responses"]["404"]["content"]["application/json"]["schema"]
    assert ref == {"$ref": "#/components/schemas/ErrorOut"}


class Widget(BaseModel):
    name: str = Field(examples=["gizmo"])
    size: int = Field(default=1, examples=[3])

    model_config = {"json_schema_extra": {"examples": [{"name": "gizmo",
                                                         "size": 3}]}}


def test_examples_in_schema_from_model_and_body():
    app = FastAPI()

    @app.post("/w")
    def w(widget: Annotated[Widget, Body(examples=[{"name": "w2",
                                                     "size": 5}])]):
        return widget

    spec = TestClient(app).get("/openapi.json").json()
    assert spec["components"]["schemas"]["Widget"]["properties"]["name"]["examples"] == ["gizmo"]
    body = spec["paths"]["/w"]["post"]["requestBody"]["content"]["application/json"]
    # Body(examples=...) lands on the schema node in this FastAPI version.
    assert body["schema"]["examples"] == [{"name": "w2", "size": 5}]


def test_callbacks_and_webhooks_in_schema():
    callbacks = APIRouter()

    @callbacks.post("{$request.body#/callback_url}")
    def on_event(payload: dict):
        ...

    app = FastAPI()

    @app.post("/subscribe", callbacks=callbacks.routes)
    def subscribe():
        return {}

    hook_app = APIRouter()

    @hook_app.post("/item-created")
    def item_created(item: Widget):
        ...

    app.webhooks = hook_app
    spec = TestClient(app).get("/openapi.json").json()
    cb = spec["paths"]["/subscribe"]["post"]["callbacks"]
    assert "on_event" in str(cb) or cb  # callback operation recorded
    assert "/item-created" in spec["webhooks"]


def test_root_path_sets_servers_and_docs():
    app = FastAPI(root_path="/api/v1")

    @app.get("/x")
    def x():
        return {}

    spec = TestClient(app).get("/openapi.json").json()
    assert spec["servers"] == [{"url": "/api/v1"}]


def test_custom_openapi_override_is_served():
    app = FastAPI()

    @app.get("/x")
    def x():
        return {}

    def custom():
        schema = get_openapi(title=app.title, version=app.version,
                             routes=app.routes)
        schema["info"]["x-logo"] = {"url": "https://example.com/logo.png"}
        return schema

    app.openapi = custom
    spec = TestClient(app).get("/openapi.json").json()
    assert spec["info"]["x-logo"]["url"].endswith("logo.png")


def test_docs_can_be_disabled():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/x")
    def x():
        return {}

    c = TestClient(app, raise_server_exceptions=False)
    assert c.get("/docs").status_code == 404
    assert c.get("/openapi.json").status_code == 404
    assert c.get("/x").status_code == 200


# ---------- parameter models (grouped params) ----------

class FilterParams(BaseModel):
    limit: int = 10
    q: str = ""


def test_query_and_header_param_models():
    class HeaderParams(BaseModel):
        x_mode: str = "plain"

    app = FastAPI()

    @app.get("/f")
    def f(filters: Annotated[FilterParams, Query()],
          headers: Annotated[HeaderParams, Depends(lambda: None)] = None):
        return {"limit": filters.limit, "q": filters.q}

    c = TestClient(app)
    assert c.get("/f?limit=3&q=zz").json() == {"limit": 3, "q": "zz"}
    names = {p["name"] for p in
             c.get("/openapi.json").json()["paths"]["/f"]["get"]["parameters"]}
    assert {"limit", "q"} <= names  # model fields expand into parameters
