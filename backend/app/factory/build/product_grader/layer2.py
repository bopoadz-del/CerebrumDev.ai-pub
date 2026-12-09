"""F-8c-2 -- Layer 2: the DeepSeek grader in a SEPARATE context.

A fresh call (no history) with its own grader system prompt, fed the
compiled brief, the rendered product and the Layer-1 results, plus validated
run memory when the runner offers it -- never the writer's prompt, transcript
or reasoning. Questions come from the blueprint. This module records what the
The pass/fail decision is re-derived from the recorded verdicts by the
Builds gate (``grade_record.certification_refusal``).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.factory.build.authority import capability_name
from app.factory.build.factory_owned import factory_owned_paths
from app.factory.build.ui_surface import _safe as screen_module_name

logger = logging.getLogger(__name__)

#: The product inputs Layer 2 may see, in this order. Run memory is a separate,
#: validated context argument and can be withheld for the blind comparison.
LAYER2_INPUTS = ("compiled_brief", "rendered_product", "layer1")

GRADER_SYSTEM_PROMPT = (
    "You are the GRADER of a generated software product, not its writer. "
    "You see only the compiled brief, the rendered product and the "
    "deterministic Layer-1 results, plus validated prior run memory when offered. "
    "Memory is context, never evidence about this source tree. For each question answer JSON "
    '{"id": str, "verdict": "PASS"|"FAIL", "evidence": str} where id is the '
    "question's id copied exactly and evidence QUOTES the product. "
    "Return ONLY a JSON list."
)
EVIDENCE_MAX = 500

#: A view that withholds a file the question is about (in the tree, not
#: shown whole) is the writer's tree not showing it: the grader cannot
#: judge what it was not shown, the question is owed in ``unasked`` and
#: blocks the round. Only the Factory's own search gap (no rendered file
#: is about the question's module) is recorded as ``not_asked``.
WITHHELD_REASON = "files it is about not shown whole"

_FENCE_START = re.compile(r"^```[A-Za-z0-9_+-]*\s*\n?")
_FENCE_END = re.compile(r"\n?```\s*$")


def _strip_fences(text: str) -> str:
    """Strip a Markdown code fence around the grader's JSON answer."""
    text = (text or "").strip()
    text = _FENCE_START.sub("", text)
    text = _FENCE_END.sub("", text)
    return text.strip()


class ContextLeak(ValueError):
    """Layer 2 was offered something other than its three inputs."""


def layer2_messages(
    inputs: Mapping[str, Any], questions: Sequence[Mapping[str, str]], *, run_memory: str = ""
) -> List[Dict[str, str]]:
    """Exactly two messages: the grader system prompt, then one user message
    whose JSON body has exactly the three inputs plus the questions, each
    sent as ``{"id", "text"}`` so the answer is matched by id. Validated run
    memory is additional context when offered, never product evidence."""
    extra = sorted(k for k in inputs if k not in LAYER2_INPUTS)
    if extra:
        raise ContextLeak(f"layer 2 refuses non-grader inputs: {extra}")
    if not questions:
        raise ValueError("layer 2 needs at least one question")
    body: Dict[str, Any] = {k: inputs.get(k) for k in LAYER2_INPUTS}
    if run_memory:
        body["run_memory"] = run_memory
    body["questions"] = [{"id": q["id"], "text": q["text"]} for q in questions]
    return [
        {"role": "system", "content": GRADER_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(body, default=str, sort_keys=True)},
    ]


def layer2_questions(blueprint: Mapping[str, Any]) -> List[Dict[str, str]]:
    """One per declared capability (asking the requirements lines the writer
    was given, else its description), one per declared screen, and always
    the grounding question. Each is a record with a positional id.

    FG-6: ``about`` is the name the question's files carry -- the
    capability's module name, the screen's module file name (the one the
    ui_surface gate requires) -- so its call leads with
    them and is asked only when they are in view. The grounding question is
    about the writer's files as a whole and carries none."""
    out: List[Dict[str, str]] = []
    for c in blueprint.get("capabilities") or []:
        reqs = [str(r).strip() for r in (c.get("requirements") or []) if str(r).strip()]
        ask = str(c.get("description") or "")
        if reqs:
            ask = f"{ask} Requirements: " + " | ".join(reqs)
        out.append({
            "capability": str(c.get("id") or ""),
            "about": capability_name(c.get("id")) if c.get("id") else "",
            "text": f"Does the product deliver capability '{c.get('id')}' as the brief asked: {ask}?",
        })
    for m in blueprint.get("ui_modules") or []:
        out.append({
            "capability": "",
            "about": screen_module_name(m),
            "text": f"Does screen '{m}' render the capability it is declared for?",
        })
    out.append({
        "capability": "",
        "about": "",
        "text": "Is every number the product shows grounded in a kernel computation or a cited source?",
    })
    for n, q in enumerate(out, 1):
        q["id"] = f"q{n}"
    return out


def _collect(
    raw_list: Sequence[Any], questions: Sequence[Mapping[str, str]]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Match answers to questions by id only. The recorded question is our
    text, never the grader's echo; an unknown or repeated id is not an
    answer. Returns (verdicts, the texts of the questions left open)."""
    by_id = {q["id"]: q for q in questions}
    clean: List[Dict[str, Any]] = []
    seen: set = set()
    for v in raw_list:
        if not isinstance(v, Mapping):
            continue
        qid = str(v.get("id") or "").strip()
        if qid not in by_id or qid in seen:
            continue
        seen.add(qid)
        ev = v.get("evidence")
        clean.append({
            "question": by_id[qid]["text"],
            "verdict": v.get("verdict"),
            "evidence": ev[:EVIDENCE_MAX] if isinstance(ev, str) else ev,
        })
    return clean, [q["text"] for q in questions if q["id"] not in seen]


def unanswerable(view: Any, about: str) -> str:
    """FG-6: why a question about ``about`` is not answerable from ``view``
    ("" when it is). The view holds only the files the question is about
    (``grader.render_product``), so it is not answerable when the view lists
    any of them as withheld (``grader.RenderedProduct.withheld``: in the
    tree, not shown whole), or when the view carries the files it shows
    (``grader.RenderedProduct.files``) and none of them is that module's own
    file. A file of the capability's own module carries the name in its
    path, or states it in its text; a mention inside one of the Factory's
    own kernel files (``factory_owned_paths``) is never the capability's own
    module, so it does not make the question answerable -- that question is
    the Factory's gap, not the writer's finding. The grader cannot judge
    what it was not shown, so the question is not asked. A view that does
    not say what it shows (a fixed render) and a question about nothing in
    particular are otherwise always asked."""
    withheld = getattr(view, "withheld", None) or {}
    if withheld:
        return WITHHELD_REASON + ": " + ", ".join(f"{p} ({why})" for p, why in withheld.items())
    files = getattr(view, "files", None)
    if not about or files is None:
        return ""
    owned = set(factory_owned_paths())
    if any(about in rel for rel in files if rel not in owned):
        return ""
    if any(about in text for rel, text in files.items() if rel not in owned):
        return ""
    return f"no rendered file is about '{about}'"


def run_layer2(
    inputs: Mapping[str, Any],
    blueprint: Mapping[str, Any],
    complete: Callable[[List[Dict[str, str]]], str],
    render: Optional[Callable[..., str]] = None,
    *,
    run_memory: str = "",
    blind_regrade_capabilities: Sequence[str] = (),
    record_exchange: bool = False,
) -> Dict[str, Any]:
    """Grade each answerable question through the product's route-aware view.
    Capabilities with fresh relevant memory also receive a paired blind
    re-grade. Blind answers only measure anchoring; the informed answer remains
    the product verdict. With ``record_exchange`` the exact messages and raw
    replies of every call are collected under the result's ``exchange_log``
    key, for the round record; the caller pops it before the grade is built."""
    questions = layer2_questions(blueprint)
    groups = [[q] for q in questions if q["about"]]
    tail = [q for q in questions if not q["about"]]
    if tail:
        groups.append(tail)
    for group in groups:
        layer2_messages(inputs, group)
    verdicts: List[Dict[str, Any]] = []
    open_fails: List[str] = []
    unasked: List[str] = []
    not_asked: List[str] = []
    blind_verdicts: List[Dict[str, Any]] = []
    exchange_log: List[Dict[str, Any]] = []
    sampled_capabilities: set[str] = set()
    compared = 0
    disagreements = 0
    answered_calls = 0
    blind_caps = {str(c) for c in blind_regrade_capabilities} if run_memory else set()

    def answer(
        view: Mapping[str, Any], group: Sequence[Mapping[str, str]], memory: str, *, blind: bool = False
    ) -> List[Any]:
        messages = layer2_messages(view, group, run_memory=memory)
        raw = complete(messages)
        if record_exchange:
            exchange_log.append({
                "blind": blind,
                "questions": [
                    {"id": q["id"], "text": q["text"], "about": str(q.get("about") or "")}
                    for q in group
                ],
                "messages": messages,
                "raw_reply": raw,
            })
        parsed = json.loads(_strip_fences(raw))
        if not isinstance(parsed, list):
            raise ValueError("not a JSON list")
        return parsed

    for original in groups:
        about = original[0]["about"]
        view = dict(inputs)
        if render is not None and about:
            view["rendered_product"] = render([about], capability=bool(original[0].get("capability")))
        why = {q["id"]: unanswerable(view.get("rendered_product"), about) for q in original}
        # A withheld file is the writer's tree not showing a file the
        # question is about: the question is owed (``unasked``) and blocks.
        # Only the Factory's own search gap (no rendered file is about the
        # question's module) is recorded as the Factory's gap
        # (``not_asked``): shown, counted, never a finding and never a block.
        unasked += [
            f"layer 2 not asked ({why[q['id']]}): {q['text']}"
            for q in original
            if why[q["id"]].startswith(WITHHELD_REASON)
        ]
        not_asked += [
            f"layer 2 not asked ({why[q['id']]}): {q['text']}"
            for q in original
            if why[q["id"]] and not why[q["id"]].startswith(WITHHELD_REASON)
        ]
        group = [q for q in original if not why[q["id"]]]
        if record_exchange:
            exchange_log.append({
                "blind": False,
                "call": "question_selection",
                "questions": [
                    {"id": q["id"], "text": q["text"], "about": str(q.get("about") or "")}
                    for q in original
                ],
                "asked": [q["id"] for q in group],
                "not_asked": {q["id"]: why[q["id"]] for q in original if why[q["id"]]},
            })
        if not group:
            continue
        try:
            parsed = answer(view, group, run_memory)
        except Exception as exc:  # noqa: BLE001 -- owed per question, not the writer's FAIL
            logger.warning("layer 2 call did not answer: %s", type(exc).__name__)
            unasked += [f"layer 2 did not answer ({type(exc).__name__}): {q['text']}" for q in group]
            continue
        answered_calls += 1
        got, missing = _collect(parsed, group)
        verdicts += got
        unasked += [f"layer 2 gave no verdict: {text}" for text in missing]
        sampled = [q for q in group if q.get("capability") in blind_caps]
        if not sampled:
            continue
        sampled_capabilities.update(str(q["capability"]) for q in sampled)
        try:
            blind_raw = answer(view, sampled, "", blind=True)
        except Exception as exc:  # noqa: BLE001 -- measurement gap is reported, not guessed
            logger.warning("blind memory re-grade did not answer: %s", type(exc).__name__)
            continue
        blind, _missing = _collect(blind_raw, sampled)
        blind_verdicts.extend(blind)
        informed_by_question = {str(v.get("question") or ""): v for v in got}
        for blind_row in blind:
            informed = informed_by_question.get(str(blind_row.get("question") or ""))
            if informed is None:
                continue
            compared += 1
            if informed.get("verdict") != blind_row.get("verdict"):
                disagreements += 1
    result = {
        # ``ran``: the layer evaluated what it could. A round whose every
        # question was a Factory search gap ran clean (the gaps sit in
        # ``not_asked``); a call that failed is owed in ``unasked`` and the
        # layer did not run.
        "ran": answered_calls > 0 or not unasked,
        "verdicts": verdicts,
        "open_fails": open_fails,
        "unasked": unasked,
        "not_asked": not_asked,
        "memory_evaluation": {
            "sampled": len(sampled_capabilities),
            "compared": compared,
            "disagreements": disagreements,
            "blind_verdicts": blind_verdicts,
        },
    }
    if record_exchange:
        result["exchange_log"] = exchange_log
    return result
