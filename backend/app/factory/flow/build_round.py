"""Step 7 as one round of the run: the Writer's loop under the run record.

``run_step7_round`` takes the run's own facts from ``docs/FLOW_RUN.json``: the
build id, and the round (one more than the step-8 rounds recorded). It runs
``build_loop.run_writer_loop`` with every Writer prompt passed through
``flow_run.check_blind`` (the Blind Rule). The round ends as the run's step
7: ``flow_run.record_step7`` records it from the receipt ``close_build`` wrote,
as ``run_step8`` records its own round. It returns the updated record and the
receipt. A loop that ends without a close writes no receipt and no entry.

The retry (orders section 12): after a step-8 round that asked for one, the
Writer gets only the failed behaviour, never the tests. The facts come from
the round's own ``RoundOutcome.feedback`` (made by code in ``qa_round``, from
the texts of the user's order and level); its ``reasons`` (for the user, tests
included) are never read here. The lead line is JSON
(``standards/retry_facts.json``). The first round takes no QA feedback; a
retry takes exactly the outcome of the last step-8 round. Anything else is
refused before any Writer call, as is an outcome that is not a
``RoundOutcome`` of whole round number and text lines, or whose Tester or
Grader receipt is of another build. The cap on rounds is the record's
(``flow_run.require_next``): no third step 7 after two step-8 rounds.

Every coder sub-agent prompt passes ``flow_run.check_blind`` too
(``blind_subagent``): a leak refuses it before the sub-agent is called.
``run_step7_from_roles`` is the round with its two calls built from their
own role settings (``roles.role_call``: the Writer and the coder sub-agent).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.factory.flow import flow_run, roles
from app.factory.flow.build_actions import SubAgentCall
from app.factory.flow.build_loop import WriterCall, run_writer_loop
from app.factory.flow.build_receipt import BuildReceipt
from app.factory.flow.llm import Messages, Post
from app.factory.flow.qa_round import RoundOutcome

RETRY_FACTS_PATH = Path(__file__).resolve().parent / "standards" / "retry_facts.json"
QA_STEP = 8


class RetryOutOfTurn(ValueError):
    """QA feedback that is not the outcome of the run's last step-8 round."""


def rounds_run(record: Dict[str, Any]) -> int:
    """How many step-8 rounds the record holds."""
    return sum(entry["step"] == QA_STEP for entry in record["steps"])


def _check_outcome(record: Dict[str, Any], retry: Any) -> None:
    if not isinstance(retry, RoundOutcome):
        raise RetryOutOfTurn(
            f"the QA feedback is a {type(retry).__name__}, not a step-8 round outcome"
        )
    if isinstance(retry.round, bool) or not isinstance(retry.round, int):
        raise RetryOutOfTurn(f"the outcome's round {retry.round!r} is not a whole number")
    if not isinstance(retry.feedback, list) or not all(
        isinstance(line, str) and line.strip() for line in retry.feedback
    ):
        raise RetryOutOfTurn("the outcome's failed behaviour is not a list of non-empty text lines")
    for name, receipt in (("Tester", retry.tester), ("Grader", retry.grader)):
        if getattr(receipt, "build_id", None) != record["build_id"]:
            raise RetryOutOfTurn(
                f"the outcome's {name} receipt is of build {getattr(receipt, 'build_id', None)!r}, "
                f"this run is build {record['build_id']!r}"
            )


def blind_subagent(subagent: SubAgentCall, qa_root: Path, product_root: Path) -> SubAgentCall:
    """``subagent`` behind the Blind Rule: the whole prompt (every message)
    passes ``flow_run.check_blind`` before the sub-agent is called."""

    def call(messages: Messages) -> dict:
        flow_run.check_blind(
            "\n".join(str(message["content"]) for message in messages), qa_root, product_root
        )
        return subagent(messages)

    return call


def retry_facts(
    record: Dict[str, Any], retry: Optional[RoundOutcome], path: Path = RETRY_FACTS_PATH
) -> List[str]:
    """The Writer's facts from the last step-8 round: the lead line, then the
    failed behaviour. ``[]`` for the first round, which has no QA round before it."""
    if retry is not None:
        _check_outcome(record, retry)
    last = record["steps"][-1] if record["steps"] else None
    if last is None or last["step"] != QA_STEP:
        if retry is not None:
            raise RetryOutOfTurn(
                "no step-8 round has run in this build: there is no QA feedback to give"
            )
        return []
    done = rounds_run(record)
    if retry is None:
        raise RetryOutOfTurn(f"step 8 round {done} ran last: its outcome must be passed")
    if last["status"] != "RETRY" or retry.status != "RETRY":
        raise RetryOutOfTurn(
            f"step 8 round {done} is recorded {last['status']} and the outcome is {retry.status}: "
            "step 7 runs again only after a RETRY"
        )
    if retry.round != done:
        raise RetryOutOfTurn(
            f"the outcome is of step 8 round {retry.round}, the last round run is {done}"
        )
    if not retry.feedback:
        raise RetryOutOfTurn(f"step 8 round {done} asked for a retry with no failed behaviour")
    lead = json.loads(Path(path).read_text(encoding="utf-8"))["lead"].format(round=done)
    return [lead, *retry.feedback]


def run_step7_round(
    product_root: Path | str,
    qa_root: Path | str,
    *,
    writer: WriterCall,
    subagent: SubAgentCall,
    retry: Optional[RoundOutcome],
    max_turns: int,
    selftest_argv: List[str],
    timeout_s: float,
) -> Tuple[Dict[str, Any], BuildReceipt]:
    """Run one step-7 round of this run, record it as the run's step 7, and
    return the updated record and the build receipt."""
    root, qa = Path(product_root), Path(qa_root)
    record = flow_run.load_flow_run(root)
    flow_run.require_next(record, 7, max_rounds=flow_run.MAX_ROUNDS)
    facts = retry_facts(record, retry)
    receipt = run_writer_loop(
        root,
        writer=writer,
        subagent=blind_subagent(subagent, qa, root),
        facts=facts,
        max_turns=max_turns,
        build_id=record["build_id"],
        round=rounds_run(record) + 1,
        selftest_argv=selftest_argv,
        timeout_s=timeout_s,
        check_prompt=lambda prompt: flow_run.check_blind(prompt, qa, root),
    )
    return flow_run.record_step7(root), receipt


def run_step7_from_roles(
    product_root: Path | str,
    qa_root: Path | str,
    *,
    retry: Optional[RoundOutcome],
    max_turns: int,
    selftest_argv: List[str],
    timeout_s: float,
    env: Optional[Dict[str, str]] = None,
    post: Optional[Post] = None,
) -> Tuple[Dict[str, Any], BuildReceipt]:
    """``run_step7_round`` with the Writer's and the coder sub-agent's calls
    built from their own ``FLOW_<ROLE>_LLM_*`` settings; a role not set is
    refused by name before any call."""
    writer = roles.role_call("writer", env=env, post=post)
    subagent = roles.role_call("coder_subagent", env=env, post=post)
    return run_step7_round(
        product_root,
        qa_root,
        writer=writer,
        subagent=subagent,
        retry=retry,
        max_turns=max_turns,
        selftest_argv=selftest_argv,
        timeout_s=timeout_s,
    )
