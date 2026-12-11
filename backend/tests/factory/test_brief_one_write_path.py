"""PR-05, level only: one write path for the build level.

The level the user picks on the Floor (the edit sheet's field, or the typed
``set_build_level``) goes on the pending proposal; only the typed Confirm
(Save) stores it. A field riding beside an action is never stored ahead of
it. After approval the level is frozen unless "Continue with new answers"
reopened the intake: a changed level is refused, the action does not run,
and the approved blueprint is unchanged. The shared action spec carries one
plain sentence per build level, read from the level data.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from app.core.session_store import create_session, get_session, update_session
from app.factory import floor_actions as fa
from app.factory import platform_chat_flow
from app.factory.floor_actions import FloorAction
from app.factory.flow import levels
from app.factory.flow import runner as flow_runner
from tests.factory.test_branch_is_platform import _failed_platform

#: Two of the data's levels other than the one the failed platform holds.
_OTHER = [lid for lid in levels.level_ids() if lid != "production"][:2]


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setenv("ENV", "test")
    monkeypatch.delenv("CEREBRUM_DEV_API_KEY", raising=False)
    monkeypatch.setenv("ALLOW_ANONYMOUS_DEV", "1")
    return TestClient(app)


def _events(text: str) -> list:
    out, event = [], ""
    for line in text.splitlines():
        if line.startswith("event:"):
            event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data = json.loads(line.split(":", 1)[1].strip())
            out.append((event, json.loads(data) if event in {"intake", "info"} else data))
    return out


def _infos(text: str) -> list:
    return [data for event, data in _events(text) if event == "info"]


def _open_session(session_id: str, proposal: dict):
    """A session before approval, holding the chat's proposal."""
    create_session(session_id, "tester")
    state = get_session(session_id)
    state.product_design.intake_proposal = dict(proposal)
    update_session(session_id, state)
    return state


def _frozen_session(tmp_path, session_id: str):
    """An approved platform whose build stopped; the intake is not reopened."""
    _out, state = _failed_platform(tmp_path, session_id)
    update_session(session_id, state)
    return get_session(session_id)


def _intake(text: str) -> dict:
    return [data for event, data in _events(text) if event == "intake"][-1]


# -- acceptance 1: propose, Save ----------------------------------------------


@pytest.mark.parametrize("level", levels.level_ids()[:2])
def test_save_stores_the_proposed_level(client, level):
    sid = "sess_pr05_save_" + level
    _open_session(sid, {"build_level": level})

    resp = client.post(f"/v1/sessions/{sid}/chat", json={"message": "", "action": "confirm_intake"})
    assert resp.status_code == 200, resp.text

    pd = get_session(sid).product_design
    assert (pd.build_level, pd.intake_proposal) == (level, None)
    assert _intake(resp.text)["declared"] == {"build_level": level}


@pytest.mark.parametrize("proposed, picked", [(_OTHER[0], _OTHER[1]), (_OTHER[1], _OTHER[0])])
def test_the_sheets_level_rides_onto_the_proposal_and_save_stores_it(client, proposed, picked):
    sid = f"sess_pr05_sheet_{proposed}_{picked}"
    _open_session(sid, {"build_level": proposed})

    resp = client.post(
        f"/v1/sessions/{sid}/chat",
        json={"message": "", "action": "confirm_intake", "build_level": picked},
    )
    assert resp.status_code == 200, resp.text
    pd = get_session(sid).product_design
    assert (pd.build_level, pd.intake_proposal) == (picked, None)


@pytest.mark.parametrize("level", ["zorblat", "fastest"])
def test_an_unknown_build_level_field_is_refused_and_keeps_nothing(client, level):
    sid = "sess_pr05_bad_level_" + level
    _open_session(sid, {"build_level": _OTHER[0]})

    resp = client.post(
        f"/v1/sessions/{sid}/chat",
        json={"message": "", "action": "confirm_intake", "build_level": level},
    )
    infos = _infos(resp.text)
    assert [(i["ok"], i.get("refused")) for i in infos] == [(False, flow_runner.UNKNOWN_LEVEL)]
    pd = get_session(sid).product_design
    assert pd.build_level is None
    assert pd.intake_proposal == {"build_level": _OTHER[0]}


@pytest.mark.parametrize("level", _OTHER)
def test_a_typed_level_without_save_is_only_a_proposal(client, level):
    sid = "sess_pr05_no_save_" + level
    _open_session(sid, {})

    resp = client.post(
        f"/v1/sessions/{sid}/chat",
        json={"message": "", "action": "set_build_level", "value": level},
    )
    assert resp.status_code == 200, resp.text
    pd = get_session(sid).product_design
    assert (pd.build_level, pd.intake_proposal) == (None, {"build_level": level})
    assert _intake(resp.text)["proposal"] == {"build_level": level}


@pytest.mark.parametrize("level", _OTHER)
def test_a_level_field_beside_another_action_is_only_a_proposal(client, level):
    sid = "sess_pr05_ride_along_" + level
    _open_session(sid, {})

    resp = client.post(
        f"/v1/sessions/{sid}/chat",
        json={"message": "", "action": "list_capabilities", "build_level": level},
    )
    assert resp.status_code == 200, resp.text
    pd = get_session(sid).product_design
    assert (pd.build_level, pd.intake_proposal) == (None, {"build_level": level})


# -- acceptance 2: the same on a reopened intake after a stopped build --------


@pytest.mark.parametrize("level", _OTHER)
def test_on_a_reopened_intake_the_changed_level_is_what_resumes(tmp_path, monkeypatch, level):
    _out, state = _failed_platform(tmp_path, f"sess_pr05_reopened_{level}")
    resumed: list = []
    monkeypatch.setattr(
        platform_chat_flow,
        "resume_failed_platform",
        lambda st, **kw: resumed.append((st.product_design.build_level, kw.get("intake_changed")))
        or {"ok": True, "summary": "resumed"},
    )

    assert platform_chat_flow.continue_with_intake(state)["ok"] is True
    frozen = platform_chat_flow.intake_frozen(state)
    assert flow_runner.propose_level(state.product_design, level, frozen=frozen).ok is True
    assert state.product_design.build_level == "production"

    platform_chat_flow.confirm_and_continue(state)
    assert resumed == [(level, True)]
    assert state.product_design.intake_reopened is False


# -- acceptance 3: approved, not reopened: refused, nothing changes -----------


@pytest.mark.parametrize("level", _OTHER)
def test_a_changed_level_on_an_approved_session_is_refused(tmp_path, client, level):
    sid = "sess_pr05_frozen_level_" + level
    _frozen_session(tmp_path, sid)
    before = copy.deepcopy(get_session(sid).product_design.blueprint)

    resp = client.post(
        f"/v1/sessions/{sid}/chat",
        json={"message": "", "action": "take_copy", "build_level": level},
    )
    infos = _infos(resp.text)
    assert [i.get("refused") for i in infos] == [flow_runner.LEVEL_FROZEN]
    assert not any("download" in i for i in infos)  # the action did not run
    pd = get_session(sid).product_design
    assert (pd.build_level, pd.intake_proposal) == ("production", None)
    assert pd.blueprint == before


@pytest.mark.parametrize("action", ["take_copy", "list_capabilities"])
def test_the_held_level_on_an_approved_session_lets_the_action_run(tmp_path, client, action):
    sid = "sess_pr05_frozen_same_" + action
    _frozen_session(tmp_path, sid)

    resp = client.post(
        f"/v1/sessions/{sid}/chat",
        json={"message": "", "action": action, "build_level": "production"},
    )
    assert resp.status_code == 200, resp.text
    assert not any(i.get("refused") == flow_runner.LEVEL_FROZEN for i in _infos(resp.text))
    assert get_session(sid).product_design.intake_proposal is None


@pytest.mark.parametrize(
    "running, approved, reopened, terminal_failure, frozen",
    [
        (True, False, True, True, True),
        (False, False, True, True, False),
        (False, True, False, True, True),
        (False, True, True, True, False),
        # The reopened mark on a build that is no longer a terminal failure
        # (it resumed, or finished) opens nothing.
        (False, True, True, False, True),
    ],
)
def test_intake_frozen_reads_running_approved_and_reopened(
    monkeypatch, running, approved, reopened, terminal_failure, frozen
):
    pd = SimpleNamespace(blueprint_approved=approved, intake_reopened=reopened)
    monkeypatch.setattr(platform_chat_flow, "has_running_build", lambda _s: running)
    monkeypatch.setattr(
        platform_chat_flow, "is_generation_terminal_failure", lambda _s, _o=None: terminal_failure
    )
    assert platform_chat_flow.intake_frozen(SimpleNamespace(product_design=pd)) == frozen


@pytest.mark.parametrize("action", ["zorblat", "approve_everything"])
def test_an_action_that_is_not_a_floor_action_is_refused_422_and_starts_nothing(client, action):
    sid = "sess_pr05_bad_action_" + action
    _open_session(sid, {"build_level": _OTHER[0]})

    resp = client.post(
        f"/v1/sessions/{sid}/chat",
        json={"message": "", "action": action},
    )
    assert resp.status_code == 422, resp.text
    assert action in resp.json()["detail"]
    pd = get_session(sid).product_design
    assert (pd.build_level, pd.blueprint) == (None, None)
    assert pd.intake_proposal == {"build_level": _OTHER[0]}


# -- acceptance 4: the action spec, and one sentence per level ----------------


@pytest.mark.parametrize("level", levels.level_ids())
def test_the_spec_carries_each_level_its_sentence_from_the_level_data(level):
    shape = fa.action_spec()["actions"][FloorAction.SET_BUILD_LEVEL.value]["value"]
    assert shape["one_of"] == levels.level_ids()
    assert list(shape["sentences"]) == shape["one_of"]
    assert shape["sentences"][level] == levels.specs_head(level)
    others = [s for lv, s in shape["sentences"].items() if lv != level]
    assert shape["sentences"][level] not in others  # each level reads differently
