"""Factory Floor chat LLM — the door that starts the coding agent.

The Floor used to intercept "approve" with a regex and never ask the chat
model anything. That meant the coding agent was a keyword side-door, not
something the conversation started.

When a factory LLM key is configured, platform chat messages go through
this orchestrator. The model returns a JSON action:

  draft_platform  — park a blueprint (architect LLM still drafts it)
  start_coder     — approve the pending blueprint and launch WRITER
  refine_blueprint — apply a refinement command already understood by
                     platform_chat_flow.apply_refinement (typed op + value)
  reply           — talk, do not start the coder
  ask_user        — ask what the level's intake allows BEFORE drafting. The
                    model sees the conversation and the Store inventory.

Code only checks the model's answer. A decision a check refuses goes back
to the model once with the reason; a model that still does not comply ends
the turn as a typed refusal. Code never rewrites the decision.

Kit-configurator vocabulary never enters this path. Exact ``approve`` /
``approved`` (the Approve button) skips the LLM and uses the regex door.
Other approval phrasing still asks the model; regex remains the fallback
when the LLM is unset, returns a soft miss (empty / ``{}``), or fails.

The coding agent still lives only inside WRITER (see
docs/factory/AGENT_IN_THE_KERNELS.md). This module does not move it into
COLLECTOR or TESTER; it only decides *when* WRITER starts.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from app.core.llm_config import get_llm_config
from app.factory.build import level_specs
from app.factory import platform_chat_flow
from app.factory.floor_actions import (
    REFINEMENT_ACTIONS,
    FloorAction,
    FloorActionError,
    parse_action,
)
from app.factory.locale_choice import declared_intake, shaped_proposal
from app.factory.product_architect import LlmSoftMiss

#: Refinements the model may apply itself. The vertical is the user's typed
#: intake: from the model it is only ever a PROPOSAL (``intake``) the user
#: confirms -- never a refinement that stores.
_MODEL_REFINEMENTS = frozenset(REFINEMENT_ACTIONS - {FloorAction.SET_VERTICAL})
from app.factory.product_architect import _llm_json_call as _architect_llm_json_call

logger = logging.getLogger(__name__)

CHAT_LLM_ENV = "PLATFORM_CHAT_LLM_ENABLED"

_ACTIONS = frozenset(
    {"draft_platform", "start_coder", "refine_blueprint", "reply", "ask_user"}
)

def saved_level(state: Any) -> Optional[str]:
    """The build level the session holds, when it is one of the level data's
    ids; anything else (unset, or a level the data does not define) is not a
    chosen level, so the chat asks the level question."""
    pd = getattr(state, "product_design", None)
    return level_specs.chosen_level(getattr(pd, "build_level", None))


def proposed_level(state: Any) -> Optional[str]:
    """A level the user named that waits for Save: the intake proposal's
    build level, when it is one of the level data's ids."""
    pd = getattr(state, "product_design", None)
    proposal = getattr(pd, "intake_proposal", None)
    if not isinstance(proposal, dict):
        return None
    return level_specs.chosen_level(proposal.get("build_level"))

#: Conversation the model is shown. The router used to send the current
#: message alone, so the chat could not hold a dialogue even in principle.
#:
#: These were 12 turns capped at 600 characters EACH, and the per-turn cap was the
#: wrong shape. The current message goes in full, so a long brief -- a domain
#: encoding sheet, a spec, a list of the customer's own rules -- was read once and
#: then shredded to its first 600 characters on every turn afterwards. The model
#: then asked again for what it had been told, or drafted on assumptions, while 12
#: lines of chit-chat passed through untouched. The one thing most worth keeping was
#: the only thing being cut.
#:
#: So: a TOTAL budget, spent newest-first, and whole turns dropped rather than every
#: turn mutilated. 120k characters is roughly 30k tokens, well inside the window of
#: the DeepSeek primary and the OpenRouter fallback.
_HISTORY_TURNS = 40
_CONVERSATION_BUDGET_CHARS = 120_000
#: When ONE turn is bigger than the whole budget, keep its head and its TAIL. The
#: end of a long brief is where the asks are ("...and it must handle VAT"), so
#: keeping only the head loses the part that was the point of sending it.
_SINGLE_TURN_TAIL_CHARS = 20_000

#: How much of the owner's question sheet the Floor prompt may carry. Whole
#: questions, as many as fit — never a question cut mid-list, because the model is
#: told to ask them in the sheet's own words and half a question is a different one.
_KIT_QUESTIONS_BUDGET_CHARS = 12_000

_SYSTEM = """You are the Cerebrum Factory Floor chat. Users describe software \
platforms in this conversation. You do not configure kit chains or invent \
block ids. You pick exactly one JSON action.

Actions:
- ask_user: ask what the INTAKE section allows and nothing else, in \
"message", in plain language, never a question the conversation already \
answers. Never ask_user when a blueprint is pending or a coding run exists.
- draft_platform: the user wants a new platform / product. Set "brief" to a \
complete restatement of what they want, folding in every answer they gave \
to the level's questions, the features they named and what they put out of \
scope. What they did not say stays unsaid -- never a guess. This drafts a blueprint; it does NOT start \
the coding agent yet. Never draft_platform on continue/resume \
— that would wipe an in-flight run.
- start_coder: launch or resume the coding agent (WRITER). Call it when \
(1) a blueprint is pending AND the user confirms (approve, go ahead, looks \
good, build it, ship it, yes), OR (2) a coding run is in-flight, stalled, \
or interrupted (no RUN_FAILED) and the user says continue / resume / keep \
going, OR (3) the last run FAILED (rework exhausted / TESTER still red) \
and the user asks to continue or try again — that RESUMES the platform \
on its own branch at the failing phase with the rework budget it had left (only \
the user's Start from scratch control makes a fresh workspace). Do not require a \
pending unapproved \
blueprint to resume. If the last run already succeeded AND the product is \
pilot-ready, do NOT call start_coder — reply that it finished. If \
code-phase 5/5 succeeded but it is NOT pilot-ready, continue/resume MUST \
call start_coder to open a pilot cycle. Do not call a code-cycle SUCCESS \
"finished" or "download ready". After a FAILED run a new brief MUST call \
draft_platform (new product); do not treat that brief as a resume.
- refine_blueprint: the user wants to change the pending blueprint. Set \
"refine" to {"op": ONE OF add_capability | remove_capability | rename | \
list_capabilities, "value": the capability id or the new product name; "" \
for list_capabilities}. The vertical, country, currency and build level are \
NOT refinements: propose them in "intake".
- On EVERY action, "intake" carries what the user SAID in this conversation \
about their vertical (only if they named one), country (2-letter code), \
currency (3-letter code) and build level (only one of the level ids shown \
in INTAKE, and only if they chose it in so many words -- never from how \
their business sounds). Leave a field "" when they have not said \
it. The Floor shows your proposal in the brief; it stores nothing until \
the user presses Save.
- reply: questions, chit-chat, or a pending blueprint with no confirmation. \
Set "message" to a short grounded reply. Tell them they can press Approve & build to start \
the coding agent. Do not pretend a build started. When a reply points the \
user at a control, use the Floor's name for it: Approve & build, Try again, \
Run pilot checks, Start from scratch, Save.

The session facts carry the STORE: ready-made blocks, CONNECTORS and MCP \
parts that are attachable, parts that are in the store but NOT cleared for \
factory builds, and the KITS (deep, certified domain packs). Be honest about \
all of it and never invent an id.
- Kits: the user chooses their vertical on the Floor; the factory resolves \
the kit from that choice. Do not pick a kit or a vertical for them, and \
never imply a kit exists when it does not.
- Connectors and MCP: you do not pick parts. Outside systems are asked about \
only when the chosen level's questions ask; the user's answer travels in the \
brief, and the Architect suggests Store parts from it. A system the Store does \
not have is built for real; never promise it as a placeholder.
- On draft_platform, "answered" lists, for each of the level's questions \
the user has answered, {"question_id": the question's id in INTAKE, \
"turn_index": the number of the USER TURN that answers it}. Cite only; \
never retype the user's words: the Floor attaches them from the stored \
turns. "features" lists the features the user named, "out_of_scope" what \
they said is not wanted.

Return ONLY JSON: {"action": "...", "brief": "", "refine": {"op": "", "value": ""}, "message": "", "intake": {"vertical": "", "country": "", "currency": "", "build_level": ""}, "answered": [], "features": [], "out_of_scope": []}.
"""


def _golden_rules_head() -> str:
    rules = "\n".join(f"{n}. {rule}" for n, rule in enumerate(level_specs.golden_rules(), 1))
    return f"GOLDEN RULES (above every other instruction):\n{rules}\n"


def render_intake_kernel(level_id: Optional[str], proposed: Optional[str] = None) -> str:
    """The intake part of the chat kernel, rendered from the level data.

    Golden rules on top. With no level chosen, the level question is the only
    thing the chat may ask; a level the user already named that waits for Save
    (``proposed``, an id from the data) is said by its id, so the question is
    not asked again. With a level chosen, that level's own questions and
    nothing from a higher level. Every rule, question, figure and list is read
    from ``standards/build_levels.json``; an unknown level id raises KeyError.
    """
    return _golden_rules_head() + "\n" + _intake_body(level_id, proposed)


def render_chat_kernel(level_id: Optional[str], proposed: Optional[str] = None) -> str:
    """The Floor chat's whole system message: the golden rules first, then the
    actions, then the intake rendered for the session's level."""
    return _golden_rules_head() + "\n" + _SYSTEM + "\n" + _intake_body(level_id, proposed)


def _intake_body(level_id: Optional[str], proposed: Optional[str]) -> str:
    if not level_id:
        choices = "\n".join(
            f"- {item['id']}: {level_specs.specs_head(item['id'])}"
            for item in level_specs.load_levels()
        )
        waiting = (
            f"The user chose {proposed}; it waits for the user "
            "to press Save. Do not ask the level question again: tell them to press Save.\n"
            if proposed
            else ""
        )
        return (
            f"INTAKE. The build level is not chosen yet. Ask this and "
            f'nothing else: "{level_specs.level_question()}" The levels:\n{choices}\n'
            f"{waiting}"
            "Do not ask any other question and do not draft until the user has "
            "chosen one of these levels in so many words."
        )
    questions = level_specs.questions_for(level_id)
    asked = "\n".join(f"- [{q['id']}] {q['text']}" for q in questions)
    excluded = level_specs.not_at_this_level(level_id)
    excluded_line = (
        "Not at this level (never ask about these, never draft them): "
        + "; ".join(excluded)
        + "\n"
        if excluded
        else ""
    )
    return (
        f"INTAKE. Build level: {level_id}.\n"
        f"{level_specs.specs_text(level_id)}\n{excluded_line}"
        f"Ask ONLY these {len(questions)} questions, word for word as written, skipping "
        f"any the conversation already answers:\n{asked}\n"
        "Ask nothing that belongs to a higher level. The user ends the questions: "
        "when they say build now, draft on that turn and ask nothing more."
    )


def _llm_json_call(messages: List[Dict[str, str]]) -> Dict[str, Any]:
    """Floor chat JSON call — uses ``CEREBRUM_CHAT_LLM_*``, never Cursor completions."""
    return _architect_llm_json_call(messages, use_chat_config=True)


def chat_llm_enabled() -> bool:
    """Route Floor chat through the LLM when factory credentials exist.

    Explicit ``PLATFORM_CHAT_LLM_ENABLED=0`` keeps regex-only routing.
    Explicit ``1`` forces the LLM path (call failures still fall back).
    Unset means: orchestrate whenever a factory API key is configured.
    """
    raw = os.getenv(CHAT_LLM_ENV, "").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True
    cfg = get_llm_config()
    if cfg.get("error") or cfg.get("mock"):
        return False
    return bool(cfg.get("api_key"))


def should_orchestrate(state: Any, message: str) -> bool:
    """True when this message should be decided by the Floor chat LLM."""
    if not chat_llm_enabled():
        return False
    if not (message or "").strip():
        return False
    # Typed Floor actions (Approve, Continue, the feature-list editor ...)
    # are dispatched before this is asked; only free text reaches the model.
    return True


def _intake_facts(pd: Any) -> str:
    """The user's typed intake as the model may describe it: declared values
    are the user's; anything unset is to be ASKED, never assumed."""
    if pd is None:
        return ""
    declared = declared_intake(pd)
    shown = ", ".join(
        f"{k}={v}" if v else f"{k}=NOT DECLARED"
        for k, v in declared.items()
    )
    line = f"Declared intake: {shown}."
    if level_specs.chosen_level(declared.get("build_level")) is None:
        line += " The build cannot start until the user chooses a build level."
    return line


def _session_facts(state: Any) -> str:
    pd = getattr(state, "product_design", None)
    if not pd or not getattr(pd, "blueprint", None):
        return "Session: no pending blueprint. start_coder is forbidden. " + _intake_facts(pd)
    bp = pd.blueprint or {}
    caps = bp.get("capabilities") or []
    cap_ids = ", ".join(str(c.get("id") or "") for c in caps if isinstance(c, dict))
    pending = not bool(pd.blueprint_approved)
    lines = [
        f"Pending blueprint: {'yes' if pending else 'no'}.",
        f"Product: {bp.get('product_name')} (vertical={bp.get('vertical')}).",
        f"Capabilities: {cap_ids or '(none)'}.",
        _intake_facts(pd),
    ]
    if getattr(pd, "generation", None):
        gen = pd.generation or {}
        lines.append(f"Last generation: {gen.get('product_id')}.")
        if gen.get("inputs_hash"):
            lines.append(f"Blueprint hash: {str(gen.get('inputs_hash'))[:12]}.")
        if gen.get("output_dir"):
            lines.append(f"Output dir: {gen.get('output_dir')}.")
        if gen.get("phases_done") is not None:
            lines.append(f"Phases done: {gen.get('phases_done')}.")
    if platform_chat_flow.is_pilot_ready(state):
        lines.append(
            "Product is pilot-ready (Store-green). start_coder is forbidden — "
            "tell the user it already finished; do not start a new product."
        )
    elif platform_chat_flow.is_handoff_awaiting_n3(state):
        lines.append(
            "Cli-pivot handed off to N3 (HANDOFF_TO_N3). continue / "
            "start_coder MUST ingest the cerebrum-builds store-gate "
            "12/12 commit status. Do NOT draft a new platform, do NOT "
            "re-enter WRITER, and do NOT launch another Background Agent."
        )
    elif platform_chat_flow.is_generation_complete(state):
        lines.append(
            "Code-phase 5/5 SUCCEEDED but the platform is NOT pilot-ready "
            "(pytest -m pilot / Store ops still open). continue/resume MUST "
            "call start_coder — that opens a pilot cycle on the same hash. "
            "Do not draft a new platform."
        )
    elif platform_chat_flow.is_generation_terminal_failure(state):
        lines.append(
            "Last coding run FAILED (rework exhausted or TESTER still red). "
            "Do NOT say 'same blueprint hash — not starting over'. A new "
            "platform brief MUST call draft_platform. continue / try again / "
            "start_coder RESUMES this platform on its own branch at the "
            "failing phase with the rework budget it had left; only the user's "
            "Start from scratch control makes a FRESH workspace (the old head "
            "is kept as an archive tag)."
        )
    elif platform_chat_flow.is_generation_resumable(state):
        point = platform_chat_flow._ledger_resume_point(state) or "the last phase"
        lines.append(
            f"Coding run is incomplete (resume at {point}). "
            "continue/resume MUST call start_coder — that resumes the same "
            "hash. Do not draft a new platform. A pending blueprint is not required."
        )
    elif pending:
        lines.append("The user must confirm before you call start_coder.")
    else:
        lines.append(
            "No pending blueprint and no interrupted coding run. "
            "start_coder is forbidden."
        )
    return " ".join(lines)


def _conversation(state: Any, message: str) -> str:
    """The recent dialogue, oldest first, without the message being decided.

    chat.py appends the user turn before routing, so the current message is
    usually the last history entry -- drop it rather than show it twice.
    """
    history = list(getattr(state, "chat_history", None) or [])
    if history and isinstance(history[-1], dict):
        last = history[-1]
        if (
            last.get("role") == "user"
            and str(last.get("content") or "").strip() == (message or "").strip()
        ):
            history = history[:-1]
    # Newest first, spending a total budget: a long turn survives whole and an old
    # turn is dropped whole. Nothing is shredded in the middle, because a brief cut
    # mid-sentence reads to the model as a brief that said less than it did.
    rendered: List[str] = []
    spent = 0
    dropped = 0
    for turn in reversed(history[-_HISTORY_TURNS:]):
        if not isinstance(turn, dict):
            continue
        text = str(turn.get("content") or "").strip()
        if not text:
            continue
        who = "User" if turn.get("role") == "user" else "Floor"
        if spent + len(text) > _CONVERSATION_BUDGET_CHARS:
            remaining = _CONVERSATION_BUDGET_CHARS - spent
            # Only the NEWEST turn is worth keeping partially; once the budget is
            # this close to spent, older turns are dropped whole and counted.
            if not rendered and remaining > _SINGLE_TURN_TAIL_CHARS * 2:
                head = text[: remaining - _SINGLE_TURN_TAIL_CHARS]
                tail = text[-_SINGLE_TURN_TAIL_CHARS:]
                cut = len(text) - len(head) - len(tail)
                rendered.append(
                    f"{who}: {head}\n[... {cut} characters elided from the middle of "
                    f"this turn; the start and the end are verbatim ...]\n{tail}"
                )
                spent = _CONVERSATION_BUDGET_CHARS
                continue
            dropped += 1
            continue
        rendered.append(f"{who}: {text}")
        spent += len(text)

    lines = list(reversed(rendered))
    if dropped:
        # Said, not silent: the model must not treat a trimmed conversation as the
        # whole of what it was told.
        lines.insert(0, f"[{dropped} earlier turn(s) dropped to fit the context "
                        f"budget — ask rather than assume what they said]")
    return "\n".join(lines) or "(this is the first message)"


def _store_inventory() -> str:
    """The Store as the chat may describe it -- so it can be honest."""
    try:
        from app.factory.store_catalog import render_for_chat, store_catalog

        return render_for_chat(store_catalog())
    except Exception:  # noqa: BLE001 -- inventory is context, never a blocker
        logger.warning("Floor chat: Store inventory unavailable", exc_info=True)
        return (
            "STORE INVENTORY: unavailable right now — do not claim any "
            "ready-made part, connector or kit."
        )



def _reasoning_kit_facts(state: Any) -> str:
    """The chosen kit's OPEN questions, for the model to ask from.

    The Floor already has a bounded number of question rounds. What it did not
    have is anything to ask ABOUT: each reasoning kit ships with every figure
    empty and each empty figure carrying the question that fills it, and the model
    could not see them. So they are listed here, read from the kit on disk -- the
    model asks them, it does not invent them.

    Two sources, in this order. Where the kit carries the DOMAIN OWNER'S OWN
    question sheet (``questions.yaml``), that is what the model asks from, in the
    owner's words, with the owner's [GATE] / [GAP] mark and the fields that domain
    requires with an answer. Where it does not, the per-quantity questions derived
    from the manifest are the fallback AND THE PROMPT SAYS THEY ARE DERIVED -- a
    model that presents "what is the rate?" as the domain's own question invites an
    answer that no rule can then use.

    Unanswered is not a blocker. The platform is built either way, the kernel
    refuses anything needing an unanswered figure and names the question, and the
    operator answers the rest later through /v1/reasoning/pending. So the model
    should ask the few that change the DESIGN and leave the operational ones to
    the platform.
    """
    try:
        from app.factory.build import reasoning_socket
        from app.factory.blocks_source import resolve_blocks_root

        pd = getattr(state, "product_design", None)
        blueprint = getattr(pd, "blueprint", None) if pd else None
        if blueprint is None:
            return (
                "REASONING KIT: none matched for this vertical yet — do not claim "
                "the platform will gate its figures."
            )
        # Resolve the Store BEFORE the kit, and pass it in. This leg already
        # resolved it two lines further down for every kit it recognised, so the
        # order costs nothing and buys the honest answer: a kit the Store
        # publishes but the alias table has no entry for was reported here as
        # "none matched for this vertical", which is a claim about the domain
        # made from a stale copy of the Store's kit list.
        root = resolve_blocks_root()
        if root is None:
            # Which kit serves a vertical is the Store's declaration; with no
            # Store the honest answer is that it cannot be read, not "none".
            return (
                "REASONING KIT: unknown (Store unreachable) — do not claim the "
                "platform will gate its figures."
            )
        kit = reasoning_socket.kit_for_vertical(blueprint, store_root=root)
        if not kit:
            return (
                "REASONING KIT: none matched for this vertical yet — do not claim "
                "the platform will gate its figures."
            )
        import pathlib as _pathlib

        import yaml as _yaml

        kit_dir = _pathlib.Path(root) / "app" / "blocks" / kit
        manifest = _yaml.safe_load(
            (kit_dir / "manifest.yaml").read_text(encoding="utf-8")
        ) or {}

        # The kit's OWN figure register, where it has one. Reported FIRST because
        # it is the only source that can already hold answers: one of the six is
        # filled in from a completed encoding sheet, and telling the model to go
        # and ask for figures a platform already holds wastes a bounded question
        # round and invites the user to restate what is on file.
        register_note = ""
        register_path = kit_dir / "design_basis.yaml"
        if register_path.is_file():
            register = _yaml.safe_load(register_path.read_text(encoding="utf-8")) or {}
            block = next((n for n in ("design_basis", "operating_basis")
                          if n in register), None)
            entries = (register.get(block) or {}) if block else {}
            answered = [n for n, spec in entries.items()
                        if (spec or {}).get("value") is not None]
            still_open = [n for n in entries if n not in answered]
            if answered:
                register_note = (
                    f" This kit ALREADY HOLDS {len(answered)} of {len(entries)} figures "
                    f"in its own register for "
                    f"{register.get('facility') or 'its declared scope'} "
                    f"({register.get('scope') or 'scope not stated'}) — do not ask for "
                    f"those again. Still open: {', '.join(sorted(still_open)) or 'none'}."
                )
            else:
                register_note = (
                    f" This kit declares a figure register of {len(entries)} figures and "
                    f"EVERY ONE IS EMPTY — no interview has run. Nothing needing one of "
                    f"them can be answered yet."
                )

        # The domain owner's own question sheet, where one exists. It beats the
        # derived per-quantity questions below, which asked "what is the rate?" --
        # one number for a whole domain. The sheet asks for the rate per package,
        # and marks each question [GATE] (blocks) or [GAP] (worth having). The
        # model asks from the sheet; it does not paraphrase it.
        sheet_path = kit_dir / "questions.yaml"
        if sheet_path.is_file():
            sheet = _yaml.safe_load(sheet_path.read_text(encoding="utf-8")) or {}
            questions = [q for q in (sheet.get("questions") or []) if isinstance(q, dict)]
            # UNMARKED gates: a question whose class cannot be read must block.
            gating = [q for q in questions if q.get("gate") is not False]
            fields = [
                str(f).strip().lower().replace(" ", "_")
                for f in (sheet.get("answer_format") or ())
                if str(f).strip().lower() != "value"
            ]
            # The owner's questions go in WHOLE. This used to cap each at 220
            # characters, and the questions worth asking are the long ones: fit-out's
            # B.2 ("your rate per package — partitions (plasterboard, glazed,
            # demountable), ceilings (grid, plasterboard/feature), raised floor,
            # ...") runs past 500, so the model was told to ask, verbatim, half a
            # question. A total budget instead, so nothing is asked in fragments.
            listed_parts: List[str] = []
            spent = 0
            for question in gating:
                text = str(question.get("text") or "").strip()
                entry = f"[{question.get('id')}] {text}"
                if spent + len(entry) > _KIT_QUESTIONS_BUDGET_CHARS and listed_parts:
                    break
                listed_parts.append(entry)
                spent += len(entry)
            listed = "; ".join(listed_parts)
            if len(listed_parts) < len(gating):
                listed += (f"; [and {len(gating) - len(listed_parts)} more gating "
                           f"questions in the sheet — ask for them by id]")
            return (
                f"REASONING KIT: {kit}. It carries the DOMAIN OWNER'S OWN question "
                f"sheet ({sheet.get('source_document') or 'questions.yaml'}): "
                f"{len(questions)} questions, {len(gating)} of them gating. Every "
                f"answer must arrive with {', '.join(fields)} — an answer short of "
                f"any of those cannot be cited and will be refused. Ask these in the "
                f"sheet's own words, never a paraphrase, and ask ONLY the ones that "
                f"change the DESIGN; the rest are operational and the platform "
                f"collects them after the build at /v1/reasoning/interview. The first "
                f"gating questions are: {listed}. An unanswered question is not a "
                f"blocker: the platform refuses anything needing it and "
                f"names the question, so NEVER invent a value to fill one, and never "
                f"tell the user a figure is in hand because the question was asked."
                + register_note
            )

        open_questions = [
            str((entry or {}).get("question") or name)
            for name, entry in (manifest.get("figures") or {}).items()
            if not isinstance(entry, dict) or entry.get("value") is None
        ]
        declared = manifest.get("figures")
        if not declared:
            # Said plainly: an absent question list is NOT "all answered". The
            # first version reported "every figure already answered" for a kit
            # that declared no figures at all, which is the most misleading thing
            # it could have said.
            if register_note:
                return f"REASONING KIT: {kit}.{register_note}"
            return (
                f"REASONING KIT: {kit} — it declares NO question list yet, so the "
                f"platform will refuse every figure it needs. Do not claim it can "
                f"answer any of them."
            )
        if not open_questions:
            return f"REASONING KIT: {kit} — every declared figure is answered."
        listed = "; ".join(open_questions[:12])
        return (
            f"REASONING KIT: {kit}, with {len(open_questions)} unanswered figure(s). "
            f"This kit has NO owner question sheet, so the questions below are DERIVED "
            f"from its quantity names and are not the domain owner's own wording — say "
            f"so if the user asks where they come from. "
            f"These are the questions the kit itself asks: {listed}. Ask only the ones "
            f"that change the DESIGN; the rest are operational and the platform "
            f"collects them later at /v1/reasoning/pending. An unanswered figure is "
            f"not a blocker — the platform refuses anything needing it and names the "
            f"question, so never invent a value to fill one." + register_note
        )
    except Exception:  # noqa: BLE001 -- kit facts are context, never a blocker
        logger.warning("Floor chat: reasoning-kit questions unavailable", exc_info=True)
        return "REASONING KIT: questions unavailable right now."


def _elicitation_facts(state: Any) -> str:
    level_id = saved_level(state)
    if level_id is None:
        return "Build level not chosen: ask the level question only."
    return f"Build level saved: {level_id}."


def _str_list(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if isinstance(x, (str, int)) and str(x).strip()][:12]


def decide(state: Any, message: str) -> Dict[str, Any]:
    """Ask the factory LLM which Floor action to take. Raises on failure."""
    # Task 3: the assistant must SEE the session's uploaded documents, the same
    # digest the draft path folds in (F-10c-a). Without it, a user asking
    # "what does my attachment say" gets "I don't see any attachment".
    digest = platform_chat_flow.uploaded_docs_digest(state)
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": render_chat_kernel(saved_level(state), proposed_level(state))},
        {
            "role": "user",
            "content": (
                _session_facts(state)
                + " "
                + _elicitation_facts(state)
                + "\n"
                + _store_inventory()
                + (digest if digest else "")
                + "\n\nConversation so far:\n"
                + _conversation(state, message)
                + _numbered_user_turns(user_turns(state, message), message)
                + "\n\nUser message:\n"
                + (message or "")
            ),
        },
    ]
    data = _llm_json_call(messages)
    decision = _decision_of(data)
    reason = decision_refusal(state, decision)
    if reason:
        # The check's reason goes back to the model, once; code does not
        # rewrite the decision.
        messages = [
            *messages,
            {"role": "assistant", "content": json.dumps(data, default=str)},
            {"role": "user", "content": f"REFUSED: {reason} Answer again with one JSON action."},
        ]
        data = _llm_json_call(messages)
        decision = _decision_of(data)
        reason = decision_refusal(state, decision)
        if reason:
            return {
                "action": REFUSED,
                "reason": reason,
                "refused_action": decision["action"],
                "intake": decision["intake"],
            }
    level_id = saved_level(state)
    if decision["action"] == "draft_platform" and level_id is not None:
        # A citation of a question or a turn that does not exist refuses the
        # whole answer here, like an unknown action does.
        decision["chat_brief"] = build_chat_brief(
            level_id,
            user_turns(state, message),
            decision["answered"],
            decision["features"],
            decision["out_of_scope"],
            decision["brief"],
            level_turn_start(state),
        )
    return decision


#: The decision a turn ends with when the model, told why, still answers
#: with something a check refuses. Not one of the model's actions.
REFUSED = "refused"

#: The typed reason on that turn's reply.
DECISION_REFUSED = "CHAT_DECISION_REFUSED"


def decision_refusal(state: Any, decision: Dict[str, Any]) -> Optional[str]:
    """Why a check refuses the model's decision, or None. Checks only; the
    reason is what the model is told."""
    action = decision.get("action")
    pd = getattr(state, "product_design", None)
    if action == "draft_platform" and saved_level(state) is None:
        return (
            "No build level is saved on this session, so nothing can be drafted. "
            f'The only thing to ask is: "{level_specs.level_question()}"'
        )
    if action == "ask_user":
        if not decision.get("message"):
            return "ask_user carries no question in message."
        if getattr(pd, "blueprint", None) or getattr(pd, "generation", None):
            return (
                "A blueprint is pending or a coding run exists: ask_user is not "
                "allowed now."
            )
        level_id = saved_level(state)
        if level_id is not None:
            limit = len(level_specs.questions_for(level_id))
            if questions_asked(state) >= limit:
                return (
                    f"All {limit} questions of the {level_id} level have been asked: "
                    "ask_user is not allowed now. Draft from what the user said, or reply."
                )
    return None


def questions_asked(state: Any) -> int:
    """How many questions the chat has put to the user under the saved level."""
    pd = getattr(state, "product_design", None)
    return int(getattr(pd, "level_questions_asked", 0) or 0)


def _decision_of(data: Any) -> Dict[str, Any]:
    """The model's answer as a typed decision; a malformed answer raises."""
    if not isinstance(data, dict):
        raise ValueError("Floor chat LLM returned a non-object")
    action = str(data.get("action") or "").strip()
    if not action:
        raise LlmSoftMiss("Floor chat LLM returned empty action")
    if action not in _ACTIONS:
        raise ValueError(f"Floor chat LLM returned unknown action {action!r}")
    decision: Dict[str, Any] = {
        "action": action,
        "brief": str(data.get("brief") or "").strip(),
        "refine": _refine_of(data.get("refine")),
        "message": str(data.get("message") or "").strip(),
        "intake": data.get("intake") if isinstance(data.get("intake"), dict) else {},
        "answered": _answered_of(data.get("answered")),
        "features": _str_list(data.get("features")),
        "out_of_scope": _str_list(data.get("out_of_scope")),
    }
    return decision


class ChatBriefError(ValueError):
    """The model cited a question or a user turn that does not exist."""


def _answered_of(raw: Any) -> List[Dict[str, Any]]:
    """The model's citations as typed rows; a row of the wrong shape is
    refused here, before any user line is attached to it."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ChatBriefError(f"answered must be a list, got {type(raw).__name__}")
    rows: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ChatBriefError(f"answered row is not an object: {item!r}")
        qid = item.get("question_id")
        idx = item.get("turn_index")
        if not isinstance(qid, str) or isinstance(idx, bool) or not isinstance(idx, int):
            raise ChatBriefError(f"answered row has the wrong shape: {item!r}")
        rows.append({"question_id": qid, "turn_index": idx})
    return rows


def user_turns(state: Any, message: str) -> List[str]:
    """The user's own lines since intake began, verbatim and in order: the
    stored elicitation turns plus the message being decided."""
    pd = getattr(state, "product_design", None)
    said = [s for s in (getattr(pd, "elicitation_turns", None) or []) if s.strip()]
    current = (message or "").strip()
    if current and (not said or said[-1] != current):
        said = [*said, current]
    return said


def record_user_turn(state: Any, message: str) -> None:
    """Store one user line. The first line stored while a level is saved
    marks where the level's own conversation starts; a line stored with no
    level saved clears the mark, so a level saved later starts after it."""
    pd = state.product_design
    if saved_level(state) is None:
        pd.level_turn_mark = None
    elif getattr(pd, "level_turn_mark", None) is None:
        pd.level_turn_mark = len(pd.elicitation_turns)
    pd.elicitation_turns = [*pd.elicitation_turns, message.strip()]


def receive_user_turn(state: Any, message: str) -> None:
    """Store the user's free-text line once, as the turn arrives, whatever
    the model then does with it."""
    if getattr(state, "product_design", None) is None or not (message or "").strip():
        return
    record_user_turn(state, message)


def level_turn_start(state: Any) -> int:
    """The index, in ``user_turns``, of the first user turn said after the
    level was saved: the stored mark, or (no line stored since the level was
    saved) the message being decided."""
    pd = getattr(state, "product_design", None)
    mark = getattr(pd, "level_turn_mark", None)
    if isinstance(mark, int) and not isinstance(mark, bool):
        return mark
    return len([s for s in (getattr(pd, "elicitation_turns", None) or []) if s.strip()])


def _numbered_user_turns(turns: List[str], message: str = "") -> str:
    """The user's turns numbered for citation. The message being decided is
    printed once, under "User message", so here it is named by its number."""
    if not turns:
        return ""
    current = (message or "").strip()
    last = len(turns) - 1
    lines = "\n".join(
        f"[{n}] (the User message below)" if n == last and t == current else f"[{n}] {t}"
        for n, t in enumerate(turns)
    )
    return "\n\nUSER TURNS (cite these numbers in answered):\n" + lines


def build_chat_brief(
    level_id: str,
    turns: List[str],
    answered: List[Dict[str, Any]],
    features: List[str],
    out_of_scope: List[str],
    text: str,
    level_start: int,
) -> Dict[str, Any]:
    """``chat_brief.v1``: the level, the user's answers word for word, the
    features named, what is out of scope, and the model's restatement.

    The model only cites ``{question_id, turn_index}``; the user's words are
    attached here from ``turns``. A question id outside the level's own list
    or a turn index that does not exist is refused (ChatBriefError). An
    unknown level id raises KeyError from the level data.

    ``user_turns`` is every user turn from ``level_start`` on (the turns said
    after the level was saved), verbatim, in order, each under its own
    ``turn_index``; a start outside the turns is refused.
    """
    if isinstance(level_start, bool) or not 0 <= level_start <= len(turns):
        raise ChatBriefError(f"level start {level_start} is outside the {len(turns)} user turns")
    allowed = {q["id"] for q in level_specs.questions_for(level_id)}
    answers: List[Dict[str, Any]] = []
    for row in answered:
        qid, idx = row["question_id"], row["turn_index"]
        if qid not in allowed:
            raise ChatBriefError(f"question {qid!r} is not a {level_id} question")
        if not 0 <= idx < len(turns):
            raise ChatBriefError(f"turn {idx} does not exist ({len(turns)} user turns)")
        answers.append({"question_id": qid, "turn_index": idx, "text": turns[idx]})
    return {
        "schema": "chat_brief.v1",
        "level": level_id,
        "answers": answers,
        "user_turns": [
            {"turn_index": i, "text": turns[i]} for i in range(level_start, len(turns))
        ],
        "features": list(features),
        "out_of_scope": list(out_of_scope),
        "text": text,
    }


def _refine_of(raw: Any) -> Dict[str, str]:
    """The model's typed refinement: {"op", "value"} as fields, never text."""
    if not isinstance(raw, dict):
        return {"op": "", "value": ""}
    return {
        "op": str(raw.get("op") or "").strip(),
        "value": str(raw.get("value") or "").strip(),
    }


def try_decide_with_reason(state: Any, message: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """``(decision, refusal_kind)``: the decision, or None plus WHY no model
    answered -- the model ladder's typed kind (``payment_refused``,
    ``rate_limited``, ``unavailable``, ``bad_request``, ``not_configured``),
    or None for a soft miss / non-provider failure.

    Sentry LoggingIntegration turns ``logger.exception`` into error events.
    Empty OpenRouter completions are expected; do not page on them.
    """
    from app.core.model_ladder import ModelUnavailable

    try:
        return decide(state, message), None
    except LlmSoftMiss as exc:
        logger.warning("Floor chat LLM miss; falling back to regex routing: %s", exc)
        return None, None
    except ModelUnavailable as exc:
        logger.warning("Floor chat LLM refused by every provider (%s): %s", exc.kind, exc)
        return None, exc.kind
    except Exception:
        logger.exception("Floor chat LLM failed; falling back to regex routing")
        return None, None


def try_decide(state: Any, message: str) -> Optional[Dict[str, Any]]:
    """Decide, or None on miss/failure (see :func:`try_decide_with_reason`)."""
    return try_decide_with_reason(state, message)[0]


def _consolidated_brief(state: Any, message: str, model_brief: str) -> str:
    """The brief the architect drafts from: the model's restatement PLUS
    the user's own words.

    The restatement is a summary, and a summary can drop the one answer
    that mattered. The verbatim turns ride along so nothing the user said
    during the questions is lost to paraphrase.
    """
    pd = getattr(state, "product_design", None)
    said = [s for s in (getattr(pd, "elicitation_turns", None) or []) if s.strip()]
    current = (message or "").strip()
    # Every line is stored as it arrives, so the line that just came in is
    # the last one stored. It is this turn's message, not an earlier answer:
    # a brief that is the only line said is not repeated under itself.
    earlier = said[:-1] if (current and said and said[-1] == current) else said
    if not earlier:
        return model_brief or message
    turns = earlier if (not current or current in earlier) else [*earlier, current]
    head = (model_brief or turns[0]).strip()
    return (
        head
        + "\n\nIn the user's own words:\n"
        + "\n".join(f"- {s}" for s in turns)
    )


#: Said when a Store kit DOES serve the vertical the user chose, but the
#: operator has not declared it ready (certified) for domain depth. Absent and
#: uncertified are different truths (live 2026-09-30: an automotive brief was
#: told "we don't have a kit" while an uncertified automotive kit sat on the
#: shelf).
UNCERTIFIED_KIT_NOTICE = (
    "Heads up: the store holds an uncertified '%s' kit \u2014 its domain depth "
    'is not verified yet. Ask in the chat to "build on %s" to use it anyway, '
    "or press Approve & build and we build a simple one fresh \u2014 that will "
    "take longer and may cost more than a certified ready kit."
)

#: Said when the Store holds something for the user's vertical but it is not a
#: certified-ready kit. The name and state come from the Store's own container
#: inventory; no vertical, kit or container name is baked in here.
HELD_BUT_NOT_READY_NOTICE = (
    "Heads up: the store holds '%s' for this industry, currently %s \u2014 "
    'its domain depth is not certified ready yet. Ask in the chat to "build on %s" '
    "to use it anyway, or press Approve & build and we build a simple one fresh \u2014 "
    "that will take longer and may cost more than a certified ready kit."
)


def _store_containers() -> Optional[List[Dict[str, Any]]]:
    """Return the Store's own domain-container inventory, or None if unreadable.

    The same endpoint the public ``GET /v1/domains`` route reads is used here,
    so the chat notice never contradicts what the Store advertises.
    """
    import httpx

    url = f"{os.getenv('CEREBRUM_API_URL', 'http://localhost:8000')}/store/containers"
    try:
        response = httpx.get(url, timeout=5.0)
        response.raise_for_status()
        data = response.json()
    except Exception:  # noqa: BLE001 -- a store we cannot reach must not crash the floor
        logger.warning("Floor chat: Store container inventory unreadable", exc_info=True)
        return None
    if not isinstance(data, dict):
        return []
    containers = data.get("containers", [])
    return containers if isinstance(containers, list) else []


def _match_container(vertical: str, containers: List[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The first container whose id or name matches the user's vertical."""
    from app.factory.store_kits import slug

    want = slug(vertical)
    for c in containers:
        if not isinstance(c, dict):
            continue
        cid = c.get("id") or ""
        name = c.get("name") or ""
        if slug(cid) == want or slug(name) == want:
            return {"name": name or cid, "state": c.get("status") or "held"}
    return None


def _kit_notice(state: Any) -> str:
    """The once-per-session notice, decided by the vertical the USER chose.

    The kit is never guessed -- not by the model from the user's business
    description, not by scanning the message for kit names. The user's
    vertical (``product_design.vertical``) is resolved against the Store's own
    declarations *and* its live container inventory: a ready kit serves it ->
    no notice; a kit serves it but is not declared ready, or a domain container
    is held without a ready kit -> a notice naming what is held and its real
    state; nothing serves it and nothing is held (or no vertical was chosen) ->
    no notice: the Store is a help, not a boundary. If the Store cannot be
    read, the chat says nothing.
    """
    pd = getattr(state, "product_design", None)
    if pd is None or getattr(pd, "kit_notice_given", False):
        return ""
    try:
        from app.factory.store_kits import (
            NO_VERTICAL,
            SERVED,
            chosen_vertical,
            domain_kits,
            resolve_vertical,
        )

        kits = domain_kits()
    except Exception:  # noqa: BLE001 -- never claim or deny a kit we cannot see
        logger.warning("Floor chat: kit shelf unavailable; no kit notice", exc_info=True)
        return ""
    choice = chosen_vertical(getattr(pd, "vertical", None))
    status, kit, _reason = (
        resolve_vertical(choice, kits) if choice != NO_VERTICAL else ("", None, "")
    )
    if status == SERVED and kit and kits.get(kit, {}).get("build_ready") is True:
        return ""
    if status == SERVED and kit:
        if not platform_chat_flow.has_pending_blueprint(state):
            # The uncertified notice names Approve & build: it waits for the turn
            # that shows that control (a pending blueprint), and is given then.
            return ""
        pd.kit_notice_given = True
        return UNCERTIFIED_KIT_NOTICE % (kit, kit)
    if choice != NO_VERTICAL:
        containers = _store_containers()
        if containers is None:
            # The Store is unreadable, so what it holds is unknown: say nothing
            # now and leave the notice unlatched for a turn where the Store
            # actually answers. The no-kit notice may only fire after a
            # successful read that lists nothing for the vertical.
            return ""
        held = _match_container(choice, containers)
        if held:
            if not platform_chat_flow.has_pending_blueprint(state):
                return ""
            pd.kit_notice_given = True
            return HELD_BUT_NOT_READY_NOTICE % (held["name"], held["state"], held["name"])
    return ""


def record_intake_proposal(state: Any, decision: Dict[str, Any]) -> None:
    """Keep what the model proposed for the user's intake, as a PROPOSAL.

    The typed fields (vertical, country, currency, build level) are not
    touched here: only the user's typed ``confirm_intake`` stores them. A new
    proposal replaces the previous one; an empty one leaves it in place.
    """
    pd = getattr(state, "product_design", None)
    if pd is None:
        return
    raw = dict(decision.get("intake") or {})
    refine = decision.get("refine") or {}
    if refine.get("op") == FloorAction.SET_VERTICAL.value and refine.get("value"):
        raw.setdefault("vertical", refine.get("value"))
    proposal = shaped_proposal(raw)
    if proposal:
        pd.intake_proposal = proposal


def apply_decision(state: Any, message: str, decision: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a decided Floor action against the session product state, and
    hand the Floor the intake line (declared fields + any pending proposal)."""
    record_intake_proposal(state, decision)
    result = _apply_decision(state, message, decision)
    pd = getattr(state, "product_design", None)
    if pd is not None and isinstance(result, dict):
        result["intake"] = platform_chat_flow.intake_view(state)
    return result


def _apply_decision(state: Any, message: str, decision: Dict[str, Any]) -> Dict[str, Any]:
    action = decision.get("action")

    if action == "start_coder":
        # No approve -> no build. A build starts only from the TYPED Floor
        # Approve / Continue action; free text (however the model reads it)
        # never spends a generation. Point the user at the control.
        pending = platform_chat_flow.has_pending_blueprint(state)
        return {
            "sse": "info",
            "ok": True,
            "summary": (
                "Press Approve & build to start the coding agent on this feature list."
                if pending
                else "Press Try again to resume the build."
            ),
            "stream_delta": True,
            "awaiting_action": "approve" if pending else "continue",
        }

    if action == REFUSED:
        return _refusal_reply(state, str(decision.get("reason") or ""))

    if action == "ask_user":
        if saved_level(state) is not None:
            # One more of the level's questions has had its turn. The check in
            # decision_refusal reads this count against the level data.
            state.product_design.level_questions_asked = questions_asked(state) + 1
        notice = _kit_notice(state)
        return {
            "sse": "info",
            "ok": True,
            "summary": (notice + " " if notice else "") + (decision.get("message") or ""),
            "stream_delta": True,
            "elicitation": True,
        }

    if action == "draft_platform":
        if platform_chat_flow.draft_refused(state):
            # The model's Draft replaces the blueprint like the typed Draft
            # and POST /product/draft, so it obeys their one frozen rule.
            return platform_chat_flow.frozen_draft_reply(state)
        level_id = saved_level(state)
        if level_id is None:
            # Spec B: nothing is drafted before the level is answered. decide()
            # already sent this back to the model; a decision that reaches
            # here anyway is refused, typed.
            return _refusal_reply(state, "")
        brief = _consolidated_brief(state, message, decision.get("brief") or "")
        chat_brief = decision.get("chat_brief") or build_chat_brief(
            level_id,
            user_turns(state, message),
            list(decision.get("answered") or []),
            list(decision.get("features") or []),
            list(decision.get("out_of_scope") or []),
            str(decision.get("brief") or "").strip(),
            level_turn_start(state),
        )
        result = platform_chat_flow.draft_from_chat(state, brief)
        result["chat_brief"] = chat_brief
        state.product_design.chat_brief = chat_brief
        state.product_design.elicitation_turns = []
        state.product_design.level_turn_mark = None
        state.product_design.level_questions_asked = 0
        # The model's own words ride along with the draft. Dropping them made
        # a draft look like a silent switch.
        said = " ".join(
            s for s in (_kit_notice(state), str(decision.get("message") or "").strip()) if s
        )
        if said and isinstance(result.get("summary"), str):
            result["summary"] = said + " " + result["summary"]
        result["sse"] = "blueprint"
        result["stream_delta"] = False
        return result

    if action == "refine_blueprint":
        refine = decision.get("refine") or {}
        refined = None
        try:
            op = parse_action(refine.get("op"))
            if op is FloorAction.SET_VERTICAL:
                # Proposed (record_intake_proposal), not applied: the user
                # confirms the vertical on the Floor.
                return {
                    "sse": "info",
                    "ok": True,
                    "summary": "Press Confirm these on the brief to use the suggested industry.",
                    "stream_delta": True,
                }
            if op in _MODEL_REFINEMENTS:
                refined = platform_chat_flow.apply_refinement(state, op, refine.get("value"))
        except FloorActionError:
            refined = None
        if refined:
            refined["sse"] = "blueprint" if refined.get("refined") else "info"
            refined["stream_delta"] = not refined.get("refined")
            return refined
        return {
            "sse": "info",
            "ok": True,
            "summary": (
                "I could not apply that change. Use the feature-list editor, "
                "rename or Edit brief on the Floor, or Approve & build."
            ),
            "stream_delta": True,
        }

    summary = decision.get("message") or (
        "A blueprint is drafted. Approve & build starts the coding agent, or refine it."
        if platform_chat_flow.has_pending_blueprint(state)
        else "Describe the platform you want and I will draft a blueprint."
    )
    return {"sse": "info", "ok": True, "summary": summary, "stream_delta": True}


def _refusal_reply(state: Any, reason: str) -> Dict[str, Any]:
    """The typed refusal a turn ends with. With no level saved it is the
    build-level refusal (the level question, from the data)."""
    from app.factory.floor_actions import require_build_level

    if saved_level(state) is None:
        refused = require_build_level(getattr(state, "product_design", None))
        if refused is not None:
            return refused
    return {
        "sse": "info",
        "ok": False,
        "refused": DECISION_REFUSED,
        "summary": reason,
        "stream_delta": True,
    }


def try_handle(state: Any, message: str) -> Optional[Dict[str, Any]]:
    """Store the user's turn, then decide + apply. None means no chat LLM
    answered (the caller then points the user at the Floor controls -- there
    is no prose fallback)."""
    receive_user_turn(state, message)
    if not should_orchestrate(state, message):
        return None
    decision = try_decide(state, message)
    if decision is None:
        return None
    return apply_decision(state, message, decision)
