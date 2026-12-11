"""Typed Floor actions: what the user asked the Factory to DO.

The Floor's controls (Approve, Continue, Run pilot, Draft, the feature-list
editor, rename, the build level, Save on a proposed level) send
an explicit ``action`` -- and a ``value`` where the action takes one -- with
the chat request. The Factory dispatches on that field. It never reads the
user's words to decide an action: free-typed text goes to the Floor chat LLM,
whose answer is itself a typed decision, and with no LLM configured free text
gets an honest pointer to the controls. (The regexes this replaces matched
"approve", "go ahead", "rename to ...", "make it a prototype" ... in the
message and decided by them.)
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from app.factory.flow import levels


class FloorAction(str, Enum):
    """Every action a Floor control can send."""

    APPROVE = "approve"
    CONTINUE = "continue"
    RUN_PILOT = "run_pilot"
    DRAFT = "draft"
    ADD_CAPABILITY = "add_capability"
    REMOVE_CAPABILITY = "remove_capability"
    RENAME = "rename"
    #: Change on the level line: puts the level the user picked (one of the
    #: level data's ids) on the proposal. Saves nothing by itself.
    SET_BUILD_LEVEL = "set_build_level"
    #: The user pressed Save on the proposed build level (their own pick, or
    #: one the chat heard them name). The ONLY way a level is saved; the
    #: model's proposal alone saves nothing.
    CONFIRM_INTAKE = "confirm_intake"
    LIST_CAPABILITIES = "list_capabilities"
    #: The ONLY action that gives a platform a fresh workspace. It first tags
    #: the platform's current head ``archive/<platform_id>/<date>`` and records
    #: it in the ledger; nothing is deleted. Continue (and every other run
    #: action) resumes the platform's one branch instead.
    START_OVER = "start_over"
    #: On a FAILED build: take the platform as it is -- the as-is export, its
    #: MANIFEST naming FAILED(gate, check, finding) and ``certified: false``.
    TAKE_COPY = "take_copy"
    #: On a FAILED build: re-open the build level for this platform. Nothing
    #: runs until the typed ``confirm_intake``, which then resumes the SAME
    #: branch of record.
    CONTINUE_WITH_INTAKE = "continue_with_intake"


#: Actions that edit a pending blueprint (feature list, name).
REFINEMENT_ACTIONS = frozenset(
    {
        FloorAction.ADD_CAPABILITY,
        FloorAction.REMOVE_CAPABILITY,
        FloorAction.RENAME,
        FloorAction.LIST_CAPABILITIES,
    }
)

#: Actions that record the user's intake (the session's typed fields). They
#: work before any blueprint exists -- the chat asks for them up front.
INTAKE_ACTIONS = frozenset({FloorAction.SET_BUILD_LEVEL, FloorAction.CONFIRM_INTAKE})

#: Actions that need a value (a capability id, a name, a level).
VALUE_REQUIRED = frozenset(
    (REFINEMENT_ACTIONS - {FloorAction.LIST_CAPABILITIES}) | {FloorAction.SET_BUILD_LEVEL}
)

#: The three choices a FAILED build offers -- typed only, never read from chat.
FAILURE_ACTIONS = frozenset(
    {FloorAction.TAKE_COPY, FloorAction.CONTINUE_WITH_INTAKE, FloorAction.START_OVER}
)

#: Actions that start or resume the coding agent.
RUN_ACTIONS = frozenset(
    {FloorAction.APPROVE, FloorAction.CONTINUE, FloorAction.RUN_PILOT, FloorAction.START_OVER}
)


#: The committed, shared action spec (repo-relative). The SPA, its browser e2e
#: and scripts/post_deploy_smoke.py all build their typed requests from this
#: one file; tests/factory/test_floor_action_spec.py fails when it differs
#: from ``action_spec()`` -- the set this module accepts.
ACTION_SPEC_PATH = "frontend/src/api/floor_actions.json"
ACTION_SPEC_SCHEMA = "floor_actions.v1"


def action_spec() -> dict:
    """Every action this module accepts, with the shape of its ``value``:
    ``null`` (no value), ``"string"`` (free text: an id, a name), or
    ``{"one_of": [...]}`` (a closed set). The build level's set is the level
    data's ids, each with the level's one-line summary from the same data,
    for the Floor to show beside it."""

    def value_shape(action: "FloorAction"):
        if action is FloorAction.SET_BUILD_LEVEL:
            return {
                "one_of": levels.level_ids(),
                "sentences": {lid: levels.specs_head(lid) for lid in levels.level_ids()},
            }
        if action in VALUE_REQUIRED:
            return "string"
        return None

    return {
        "schema": ACTION_SPEC_SCHEMA,
        "source": "backend/app/factory/floor_actions.py",
        "actions": {a.value: {"value": value_shape(a)} for a in FloorAction},
    }


class FloorActionError(ValueError):
    """An action the Floor does not define, or one missing its value."""


def parse_action(raw: Optional[str]) -> Optional[FloorAction]:
    """The typed action, or None when the request carries none.

    An unknown action is refused, never guessed at.
    """
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return FloorAction(text)
    except ValueError as exc:
        raise FloorActionError(
            f"unknown Floor action {text!r}; expected one of "
            + ", ".join(a.value for a in FloorAction)
        ) from exc


#: The typed reason a run action is refused while no level is chosen.
BUILD_LEVEL_REQUIRED = "BUILD_LEVEL_REQUIRED"


def require_build_level(product_design: Any) -> Optional[dict]:
    """None when the session carries a chosen build level; otherwise the
    typed refusal a run action returns. There is no default level: the build
    waits for the user's choice."""
    if str(getattr(product_design, "build_level", None) or "").strip():
        return None
    choices = "; ".join(f"{lid} ({levels.specs_head(lid)})" for lid in levels.level_ids())
    return {
        "sse": "info",
        "ok": False,
        "refused": BUILD_LEVEL_REQUIRED,
        "summary": (
            f"Choose the build level before the build starts: {choices}. "
            "Nothing is built until you choose."
        ),
        "awaiting_action": FloorAction.SET_BUILD_LEVEL.value,
        "stream_delta": True,
    }


#: The state a build-status read reports when the session names a workspace
#: that is not on the server.
BUILD_NOT_FOUND = "not_found"

#: The build actions a state can offer, by the ids the Floor's action bar
#: uses. Each one names the door the server accepts it at: the chat's typed
#: action (``try_again`` = continue, ``download_copy`` = take_copy then the
#: as-is package, ``change_answers`` = continue_with_intake, ``start_over``,
#: ``run_pilot``), the coder-control route (``stop``), the package route
#: (``download_platform``), the repository link (``open_repo``) or a fresh
#: status read (``check_again``).
BUILD_ACTION_IDS = (
    "stop",
    "try_again",
    "change_answers",
    "download_copy",
    "start_over",
    "download_platform",
    "open_repo",
    "run_pilot",
    "check_again",
)


def as_is_copy_offered(build: Any) -> bool:
    """Whether the platform may be taken as a copy as it stands: the build
    stopped (it failed, or it stalled) and nothing is working on it.

    The rule the ``download_copy`` action in the list below and the typed
    ``take_copy`` both read, on the live status; the package route refuses a
    stalled build by it too, so the route serves every copy these two offer.
    (The route's ``as_is`` download also answers the explicit ask in other
    finished states; that wider rule is its own and is not offered here.) A
    build that is building, and a stalled one whose runner is still alive
    (``runner_live``), would hand over a splice of two writer passes."""
    if not isinstance(build, dict):
        return False
    state = build.get("state")
    return state == "failed" or (state == "stalled" and not build.get("runner_live"))


def allowed_build_actions(build: Any, *, reaches_pilot: Optional[bool] = None) -> list:
    """The ordered build actions the server will accept in this state.

    Read from typed fields only -- the state, the stop record's kind, the
    runner flag, the pilot flag and the delivery link -- and kept in step
    with the doors that accept them: ``download_copy`` is offered exactly
    when :func:`as_is_copy_offered` (a failed build, and a stalled one
    nothing is working on); ``continue_with_intake`` answers only a failed
    run, so a stalled one does not offer it; a finished run offers no
    stopped-build action at all. ``reaches_pilot`` is the session's build
    level (False: the level stops at code, so no pilot checks are offered)."""
    if not isinstance(build, dict):
        return []
    state = build.get("state")
    if state == BUILD_NOT_FOUND:
        return ["check_again", "start_over"]
    if state == "building":
        return ["try_again"] if build.get("n3_waiting") else ["stop"]
    if state == "stalled":
        if as_is_copy_offered(build):
            return ["try_again", "download_copy", "start_over"]
        return ["try_again", "start_over"]
    if state == "failed":
        kind = str((build.get("stop") or {}).get("kind") or "")
        if kind == "check_failed":
            return ["try_again", "change_answers", "download_copy", "start_over"]
        return ["try_again", "download_copy", "change_answers", "start_over"]
    if state == "succeeded":
        actions = []
        if build.get("repo_url") and build.get("delivery_format") != "zip":
            actions.append("open_repo")
        actions.append("download_platform")
        if not build.get("pilot_ready") and reaches_pilot is not False:
            actions.append("run_pilot")
        return actions
    return []
