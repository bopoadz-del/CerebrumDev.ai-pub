"""Typed Floor actions: what the user asked the Factory to DO.

The Floor's controls (Approve, Continue, Run pilot, Draft, the feature-list
editor, rename, vertical, the build level, Confirm on a proposed intake) send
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

from app.factory.build.build_level import (
    BARS,
    BuildLevel,
    BuildLevelError,
    LevelBar,
    parse_build_level,
)


class FloorAction(str, Enum):
    """Every action a Floor control can send."""

    APPROVE = "approve"
    CONTINUE = "continue"
    RUN_PILOT = "run_pilot"
    DRAFT = "draft"
    ADD_CAPABILITY = "add_capability"
    REMOVE_CAPABILITY = "remove_capability"
    RENAME = "rename"
    SET_VERTICAL = "set_vertical"
    #: Change on the intake line: puts the level the user picked (prototype |
    #: light | pilot | production) on the proposal. Stores nothing by itself.
    SET_BUILD_LEVEL = "set_build_level"
    #: The user pressed Confirm on the intake the chat proposed (vertical,
    #: country, currency, build level). The ONLY way a proposal becomes the
    #: session's typed fields; the model's proposal alone stores nothing.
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
    #: On a FAILED build: re-open the intake (country, currency, build level,
    #: vertical) for this platform. Nothing runs until the typed
    #: ``confirm_intake``, which then resumes the SAME branch of record.
    CONTINUE_WITH_INTAKE = "continue_with_intake"
    #: The legacy kit-chain configurator (chain suggestion over the user's
    #: documents) -- reached by this typed action, never by kit vocabulary.
    CHAIN = "chain"


#: Actions that edit a pending blueprint (feature list, name, vertical).
REFINEMENT_ACTIONS = frozenset(
    {
        FloorAction.ADD_CAPABILITY,
        FloorAction.REMOVE_CAPABILITY,
        FloorAction.RENAME,
        FloorAction.SET_VERTICAL,
        FloorAction.LIST_CAPABILITIES,
    }
)

#: Actions that record the user's intake (the session's typed fields). They
#: work before any blueprint exists -- the chat asks for them up front.
INTAKE_ACTIONS = frozenset({FloorAction.SET_BUILD_LEVEL, FloorAction.CONFIRM_INTAKE})

#: Actions that need a value (a capability id, a name, a vertical, a level).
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


def level_sentence(bar: LevelBar) -> str:
    """One plain sentence on what a build level asks of the build, put
    together from the level's own bar (how far it runs, whether template
    code fails it, whether every check is enforced) -- never typed per level.
    """
    if not bar.reaches_pilot:
        return (
            "Done when the code passes its own tests; the product is not "
            "started or checked against your acceptance tests."
        )
    parts = ["The finished product is started and checked against your acceptance tests"]
    parts.append(
        "code that is mostly Factory templates fails it"
        if bar.thin_success_is_failure
        else "code that is mostly Factory templates still passes"
    )
    parts.append(
        "every check must pass, the security scan included."
        if bar.full_floor
        else "the security scan is advice only."
    )
    return "; ".join(parts)


def action_spec() -> dict:
    """Every action this module accepts, with the shape of its ``value``:
    ``null`` (no value), ``"string"`` (free text: an id, a name, a vertical),
    or ``{"one_of": [...]}`` (a closed set). The build level's set also
    carries one plain sentence per level, for the Floor to show beside it."""

    def value_shape(action: "FloorAction"):
        if action is FloorAction.SET_BUILD_LEVEL:
            return {
                "one_of": [level.value for level in BuildLevel],
                "sentences": {level.value: level_sentence(BARS[level]) for level in BuildLevel},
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


def parse_level(raw: Optional[str]) -> BuildLevel:
    try:
        return parse_build_level(raw)
    except BuildLevelError as exc:
        raise FloorActionError(str(exc)) from exc


#: The typed reason a run action is refused while no level is chosen.
BUILD_LEVEL_REQUIRED = "BUILD_LEVEL_REQUIRED"


def require_build_level(product_design: Any) -> Optional[dict]:
    """None when the session carries a chosen build level (one of the level
    data's ids, ``level_specs.chosen_level``); otherwise the typed refusal a
    run action returns. There is no default level: the build waits for the
    user's choice. The levels and the question are the level data's."""
    from app.factory.build import level_specs

    if level_specs.chosen_level(getattr(product_design, "build_level", None)):
        return None
    return {
        "sse": "info",
        "ok": False,
        "refused": BUILD_LEVEL_REQUIRED,
        "summary": (
            "Nothing is built until you choose a level ("
            + " | ".join(level_specs.level_ids())
            + "). "
            + level_specs.level_question()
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
