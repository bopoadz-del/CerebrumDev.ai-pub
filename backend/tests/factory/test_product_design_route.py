"""GET /v1/sessions/{id}/product (``get_product_design``): what the Floor reads
before any build exists -- the selected build engine with its level list, and
the session's blueprint rendered as YAML."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.session_store import create_session, get_session, update_session
from app.factory.flow import levels
from app.factory.product_architect import ProductBlueprint, blueprint_to_yaml
from app.main import app
from app.routers.session_product import get_product_design
from tests.factory.blocks_root import real_blocks_root

ENGINE_ENV = "FACTORY_BUILD_ENGINE"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("CEREBRUM_BLOCKS_ROOT", str(real_blocks_root()))
    monkeypatch.setenv("ENV", "test")
    monkeypatch.delenv("CEREBRUM_DEV_API_KEY", raising=False)
    monkeypatch.setenv("ALLOW_ANONYMOUS_DEV", "1")
    return TestClient(app)


def _blueprint(product_id: str, name: str) -> dict:
    return ProductBlueprint(
        schema_version="product_blueprint.v1",
        product_id=product_id,
        product_name=name,
        vertical="health",
        summary="s",
        capabilities=[{"id": "records", "description": "Keeps records"}],
    ).model_dump(mode="json")


def _get(client: TestClient, session_id: str) -> dict:
    reply = client.get(f"/v1/sessions/{session_id}/product")
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_the_route_under_test_is_the_product_get():
    assert get_product_design.__name__ in {
        route.endpoint.__name__ for route in app.routes if getattr(route, "path", "").endswith("/{session_id}/product")
    }


@pytest.mark.parametrize(
    "session_id, engine",
    [("sess_pd_flow_a", "flow"), ("sess_pd_flow_b", "FLOW"), ("sess_pd_runner_a", ""), ("sess_pd_runner_b", "runner")],
)
def test_the_reply_names_the_selected_engine_and_its_levels(client, monkeypatch, session_id, engine):
    monkeypatch.setenv(ENGINE_ENV, engine)
    create_session(session_id, "tester")
    body = _get(client, session_id)
    assert body["session_id"] == session_id
    if engine.lower() == "flow":
        assert body["build_engine"] == "flow"
        assert body["build_levels"] == levels.level_ids()
        assert body["build_levels"]
    else:
        assert body["build_engine"] == "runner"
        assert body["build_levels"] is None


@pytest.mark.parametrize(
    "session_id, product_id, name",
    [("sess_pd_bp_a", "clinic", "Clinic"), ("sess_pd_bp_b", "depot", "Depot")],
)
def test_a_session_blueprint_is_rendered_as_yaml_and_none_without_one(client, monkeypatch, session_id, product_id, name):
    monkeypatch.delenv(ENGINE_ENV, raising=False)
    create_session(session_id, "tester")
    empty = _get(client, session_id)
    assert empty["blueprint"] is None
    assert empty["blueprint_yaml"] is None

    blueprint = _blueprint(product_id, name)
    state = get_session(session_id)
    assert state is not None
    state.product_design.blueprint = blueprint
    update_session(session_id, state)

    body = _get(client, session_id)
    assert body["blueprint"] == blueprint
    assert body["blueprint_yaml"] == blueprint_to_yaml(ProductBlueprint.model_validate(blueprint))
    assert product_id in body["blueprint_yaml"]
