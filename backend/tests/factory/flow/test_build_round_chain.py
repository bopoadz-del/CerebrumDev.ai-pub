"""Chain: a product root with an approved plan, a run record and a sealed QA
brief -> ``build_round.run_step7_round`` -> the Writer's loop -> the receipt
-> the run's step-7 entry.

The run's build id and round come from the record. A retry's facts are the
last step-8 round's failed behaviour only (never its reasons, never list
text); every prompt passes the Blind Rule check before the Writer sees it.
Each refusal happens before any Writer call."""

from __future__ import annotations

import dataclasses
import sys

import pytest

import app.factory.flow.build_loop as bl

import app.factory.flow.build_round as br
import app.factory.flow.flow_run as flow_run
import app.factory.flow.plan_review as plan_review
import app.factory.flow.qa_brief as qa_brief
import app.factory.flow.roles as roles
from app.factory.flow import architect_order
from app.factory.flow.brief_compiler import BLIND_SENTENCE
from app.factory.flow.build_receipt import RECEIPT_RELPATH
from app.factory.flow.plan_review import sha256_of
from app.factory.flow.qa_receipts import GraderReceipt, TesterReceipt
from app.factory.flow.qa_round import RoundOutcome
from tests.factory.flow.build_root import make_root
from tests.factory.flow.test_build_actions_chain import FakeAgent
from tests.factory.flow.test_build_loop_chain import FakeWriter

BUILD = "b" * 32
START = {"argv": ["run"], "port": 8000, "health": "/health"}
GREEN = [sys.executable, "-c", "print('ok')"]
ORDER_ONLY = "a line of the user's order that the brief never repeats"
CRITERION = "the sealed grading criterion text that only the Grader holds"


def _product(tmp_path, level, steps, paths=("svc/a.py",)):
    product, qa = tmp_path / "product", tmp_path / "qa"
    product.mkdir()
    make_root(product, list(paths), level=level, write_files=False)
    order = architect_order.load_order(product)
    architect_order.write_order(
        product, order.model_copy(update={"unassigned_requirements": [ORDER_ONLY]})
    )
    plan_review.write_review(
        product,
        plan_review.PlanReview(
            build_id=BUILD,
            level=level,
            decision="approved",
            blocked_reason=None,
            approved_plan_sha256=plan_review.sha256_of(product / plan_review.PLAN_RELPATH),
            approved_plan_json_sha256=plan_review.sha256_of(product / plan_review.PLAN_JSON_RELPATH),
            approved_order_sha256=plan_review.sha256_of(product / plan_review.ORDER_RELPATH),
            approved_brief_sha256=plan_review.sha256_of(product / plan_review.BRIEF_RELPATH),
            coder_trace="absent",
            rounds=[],
        ),
    )
    entries = [
        {"step": n, "status": s, "files": [{"file": "f", "sha256": "0" * 64}]} for n, s in steps
    ]
    flow_run.write_flow_run(product, {"build_id": BUILD, "outcome": "running", "steps": entries})
    testing = [
        qa_brief.TestingItem(
            id="t1",
            covers=[{"level_item": 0}],
            probe={"kind": "http", "method": "GET", "path": "/svc_a"},
            expect={"status": 200},
        )
    ]
    grading = [
        qa_brief.GradingItem(
            id="g1", covers=[{"level_item": 0}], criterion=CRITERION, evidence="the product's files"
        )
    ]
    brief = qa_brief.QaBrief(
        schema=qa_brief.QA_BRIEF_SCHEMA,
        build_id=BUILD,
        level=level,
        seed="s",
        approved_plan_sha256="p",
        fingerprint=qa_brief.fingerprint(testing, grading),
        testing=testing,
        grading=grading,
    )
    qa.mkdir()
    (qa / qa_brief.QA_BRIEF_NAME).write_text(brief.model_dump_json(by_alias=True), encoding="utf-8")
    return product, qa


def _outcome(status, round_, feedback, reasons=()):
    tester = TesterReceipt(
        build_id=BUILD, fingerprint="f", status="FAIL", results=[], reason="a probe failed"
    )
    grader = GraderReceipt(
        build_id=BUILD,
        fingerprint="f",
        level="prototype",
        status="FAIL",
        verdicts=[],
        reason="an item not met",
    )
    return RoundOutcome(status, round_, tester, grader, list(feedback), list(reasons))


def _writer(paths):
    return FakeWriter(
        [
            {
                "actions": [
                    *({"action": "write", "path": p, "content": f"{p}\n"} for p in paths),
                    {"action": "close", "start": START},
                ]
            }
        ]
    )


def _round(product, qa, writer, retry, selftest=GREEN, max_turns=3):
    return br.run_step7_round(
        product,
        qa,
        writer=writer,
        subagent=FakeAgent([]),
        retry=retry,
        max_turns=max_turns,
        selftest_argv=selftest,
        timeout_s=30,
    )


FIRST = [(2, "written"), (3, "written"), (4, "written"), (5, "approved"), (6, "written")]
AFTER_RETRY = FIRST + [(7, "BUILT"), (8, "RETRY")]


@pytest.mark.parametrize(
    "level,paths", [("prototype", ["svc/a.py"]), ("pilot", ["pkg/x.py", "pkg/y.py"])]
)
def test_the_first_round_runs_under_the_records_build_and_round_one_with_no_qa_facts(
    tmp_path, level, paths
):
    product, qa = _product(tmp_path, level, FIRST, paths)
    writer = _writer(paths)
    _record, receipt = _round(product, qa, writer, None)
    assert (receipt.build_id, receipt.round) == (BUILD, 1)
    assert (product / RECEIPT_RELPATH).is_file()
    lead = br.retry_facts.__defaults__[0].read_text(encoding="utf-8")
    assert BLIND_SENTENCE in writer.prompts()[0]
    assert "Step 8, round" not in writer.prompts()[0] and "Step 8, round" in lead


@pytest.mark.parametrize(
    "feedback",
    [[ORDER_ONLY], [ORDER_ONLY, "the product does not start with its declared start command"]],
)
def test_a_retry_gives_the_writer_the_failed_behaviour_only_and_runs_as_round_two(
    tmp_path, feedback
):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    secret = f"t1: expected status 200 at /svc_a; {CRITERION}"
    writer = _writer(["svc/a.py"])
    facts = br.retry_facts(flow_run.load_flow_run(product), _outcome("RETRY", 1, feedback))
    _record, receipt = _round(
        product, qa, writer, _outcome("RETRY", 1, feedback, reasons=[secret, "g1: why"])
    )
    assert (receipt.build_id, receipt.round) == (BUILD, 2)
    prompt = writer.prompts()[0]
    assert facts[0] == "Step 8, round 1: " + facts[0].split(": ", 1)[1] and facts[1:] == feedback
    assert all(line in prompt for line in facts)
    assert secret not in prompt and "g1: why" not in prompt and CRITERION not in prompt


@pytest.mark.parametrize("leak", [CRITERION, f"make this hold: {CRITERION}"])
def test_feedback_carrying_sealed_list_text_is_refused_before_any_writer_call(tmp_path, leak):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    writer = _writer(["svc/a.py"])
    with pytest.raises(flow_run.BlindRuleBroken):
        _round(product, qa, writer, _outcome("RETRY", 1, [leak]))
    assert writer.sent == []
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize(
    "steps,retry,match",
    [
        (FIRST, _outcome("RETRY", 1, [ORDER_ONLY]), "no step-8 round has run"),
        (FIRST + [(7, "BUILT"), (8, "RETRY")], None, "its outcome must be passed"),
        (AFTER_RETRY, _outcome("HOLD", 1, [ORDER_ONLY]), "only after a RETRY"),
        (FIRST + [(7, "BUILT"), (8, "PASS")], _outcome("RETRY", 1, [ORDER_ONLY]), "recorded PASS"),
        (AFTER_RETRY, _outcome("RETRY", 2, [ORDER_ONLY]), "round 2, the last round run is 1"),
        (AFTER_RETRY, _outcome("RETRY", 1, []), "no failed behaviour"),
    ],
)
def test_qa_feedback_that_is_not_the_last_rounds_retry_is_refused_before_any_writer_call(
    tmp_path, steps, retry, match
):
    product, qa = _product(tmp_path, "prototype", steps)
    writer = _writer(["svc/a.py"])
    with pytest.raises(br.RetryOutOfTurn, match=match):
        _round(product, qa, writer, retry)
    assert writer.sent == []


@pytest.mark.parametrize(
    "steps,outcome,error",
    [
        (AFTER_RETRY + [(7, "BUILT"), (8, "RETRY")], "running", flow_run.FlowRunInvalid),
        (AFTER_RETRY, "held_qa", flow_run.RunNotRunning),
    ],
)
def test_no_round_past_the_cap_or_after_the_run_ended(tmp_path, steps, outcome, error):
    product, qa = _product(tmp_path, "prototype", FIRST)
    entries = [
        {"step": n, "status": s, "files": [{"file": "f", "sha256": "0" * 64}]} for n, s in steps
    ]
    flow_run.write_flow_run(product, {"build_id": BUILD, "outcome": outcome, "steps": entries})
    writer = _writer(["svc/a.py"])
    with pytest.raises(error):
        _round(product, qa, writer, _outcome("RETRY", 2, [ORDER_ONLY]))
    assert writer.sent == []


@pytest.mark.parametrize("inside", ["qa", "docs/qa"])
def test_a_qa_root_inside_the_product_is_refused_before_any_writer_call(tmp_path, inside):
    product, _qa = _product(tmp_path, "prototype", FIRST)
    writer = _writer(["svc/a.py"])
    with pytest.raises(qa_brief.QaRootInsideProduct):
        _round(product, product / inside, writer, None)
    assert writer.sent == []


@pytest.mark.parametrize("round_", [1, 2])
def test_the_lead_line_comes_from_the_json_hints(tmp_path, round_):
    hints = tmp_path / "hints.json"
    hints.write_text('{"lead": "round {round} lead"}', encoding="utf-8")
    steps = FIRST + [(7, "BUILT"), (8, "RETRY")] * round_
    record = {"build_id": BUILD, "steps": [{"step": n, "status": s} for n, s in steps]}
    assert br.retry_facts(record, _outcome("RETRY", round_, [ORDER_ONLY]), hints) == [
        f"round {round_} lead",
        ORDER_ONLY,
    ]


RED = [sys.executable, "-c", "raise SystemExit(3)"]


@pytest.mark.parametrize(
    "steps,retry,selftest,status",
    [
        (FIRST, None, GREEN, "BUILT"),
        (AFTER_RETRY, _outcome("RETRY", 1, [ORDER_ONLY]), RED, "NOT_BUILT"),
    ],
)
def test_the_round_is_recorded_as_the_runs_step_7_from_the_receipt_it_wrote(
    tmp_path, steps, retry, selftest, status
):
    product, qa = _product(tmp_path, "prototype", steps)
    record, receipt = _round(product, qa, _writer(["svc/a.py"]), retry, selftest)
    assert receipt.status == status
    assert record == flow_run.load_flow_run(product)
    assert len(record["steps"]) == len(steps) + 1 and record["outcome"] == "running"
    assert record["steps"][-1] == {
        "step": 7,
        "status": status,
        "files": [{"file": RECEIPT_RELPATH, "sha256": sha256_of(product / RECEIPT_RELPATH)}],
    }


@pytest.mark.parametrize("steps,max_turns", [(FIRST, 1), (AFTER_RETRY, 2)])
def test_a_round_the_writer_never_closes_records_no_step_7(tmp_path, steps, max_turns):
    product, qa = _product(tmp_path, "prototype", steps)
    retry = _outcome("RETRY", 1, [ORDER_ONLY]) if steps == AFTER_RETRY else None
    before = flow_run.load_flow_run(product)
    writer = FakeWriter(
        [{"actions": [{"action": "write", "path": "svc/a.py", "content": "x\n"}]}] * max_turns
    )
    with pytest.raises(bl.BuildNotClosed):
        _round(product, qa, writer, retry, max_turns=max_turns)
    assert flow_run.load_flow_run(product) == before
    assert not (product / RECEIPT_RELPATH).exists()


class _TesterRan(Exception):
    pass


@pytest.mark.parametrize("steps", [FIRST, AFTER_RETRY])
def test_the_tester_runs_only_after_the_round_recorded_step_7(tmp_path, monkeypatch, steps):
    """Spec C, sequential gates: the Tester cannot run before step 7 ends.
    ``flow_run.run_step8`` refuses, before the Tester is called, a record whose
    last step is not 7; once this round records step 7 the same call reaches
    the Tester."""
    product, qa = _product(tmp_path, "prototype", steps)
    retry = _outcome("RETRY", 1, [ORDER_ONLY]) if steps == AFTER_RETRY else None
    calls = []

    def tester(*args, **kwargs):
        calls.append(args)
        raise _TesterRan()

    monkeypatch.setattr(flow_run.qa_round, "run_qa_round", tester)
    step8 = dict(llm=object(), evidence_max_bytes=100_000, boot_timeout_s=20, http_timeout_s=5)
    before = flow_run.load_flow_run(product)
    with pytest.raises(flow_run.FlowRunInvalid, match="step 8 cannot follow step"):
        flow_run.run_step8(product, qa, **step8)
    assert calls == [] and flow_run.load_flow_run(product) == before

    _round(product, qa, _writer(["svc/a.py"]), retry)
    with pytest.raises(_TesterRan):
        flow_run.run_step8(product, qa, **step8)
    assert len(calls) == 1


# --- #418 grade 1, fault 2: every coder sub-agent prompt passes the Blind Rule check ---


def _delegating_writer(task, path="svc/a.py"):
    return FakeWriter(
        [{"actions": [{"action": "delegate", "paths": [path], "agent": "one", "task": task}]}]
    )


@pytest.mark.parametrize(
    "task,on_disk",
    [
        (f"make this hold: {CRITERION}", None),
        ("write the module", f"# {CRITERION}\n"),
    ],
)
def test_a_subagent_prompt_carrying_sealed_list_text_is_refused_before_the_subagent_call(
    tmp_path, task, on_disk
):
    product, qa = _product(tmp_path, "prototype", FIRST)
    if on_disk is not None:
        (product / "svc").mkdir(exist_ok=True)
        (product / "svc" / "a.py").write_text(on_disk, encoding="utf-8")
    agent = FakeAgent([{"actions": [{"action": "write", "path": "svc/a.py", "content": "x\n"}]}])
    with pytest.raises(flow_run.BlindRuleBroken):
        br.run_step7_round(
            product,
            qa,
            writer=_delegating_writer(task),
            subagent=agent,
            retry=None,
            max_turns=3,
            selftest_argv=GREEN,
            timeout_s=30,
        )
    assert agent.sent == []
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize("task", ["write the module", "make svc/a.py answer its route"])
def test_blind_subagent_passes_a_clean_prompt_and_refuses_a_leak(tmp_path, task):
    product, qa = _product(tmp_path, "prototype", FIRST)
    agent = FakeAgent([{"actions": []}])
    guarded = br.blind_subagent(agent, qa, product)
    clean = [
        {"role": "system", "content": BLIND_SENTENCE},
        {"role": "user", "content": task},
    ]
    assert guarded(clean) == {"actions": []} and agent.sent == [clean]
    with pytest.raises(flow_run.BlindRuleBroken):
        guarded([clean[0], {"role": "user", "content": f"{task} {CRITERION}"}])
    with pytest.raises(flow_run.BlindRuleBroken):
        guarded([{"role": "user", "content": task}])
    assert agent.sent == [clean]


# --- #418 grade 1, fault 3 and the also-fix: the outcome's types and its build ---


def _other_build(outcome, which):
    receipt = getattr(outcome, which).model_copy(update={"build_id": "c" * 32})
    return dataclasses.replace(outcome, **{which: receipt})


@pytest.mark.parametrize(
    "retry,match",
    [
        (dataclasses.replace(_outcome("RETRY", 1, [ORDER_ONLY]), round=True), "not a whole number"),
        (dataclasses.replace(_outcome("RETRY", 1, [ORDER_ONLY]), round="1"), "not a whole number"),
        (dataclasses.replace(_outcome("RETRY", 1, []), feedback="abc"), "non-empty text lines"),
        (_outcome("RETRY", 1, [ORDER_ONLY, " "]), "non-empty text lines"),
        (_outcome("RETRY", 1, [ORDER_ONLY, 7]), "non-empty text lines"),
        ({"status": "RETRY", "round": 1, "feedback": [ORDER_ONLY]}, "not a step-8 round outcome"),
        (_other_build(_outcome("RETRY", 1, [ORDER_ONLY]), "tester"), "Tester receipt is of build"),
        (_other_build(_outcome("RETRY", 1, [ORDER_ONLY]), "grader"), "Grader receipt is of build"),
    ],
)
def test_an_outcome_of_the_wrong_form_or_another_build_is_refused_before_any_writer_call(
    tmp_path, retry, match
):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    writer = _writer(["svc/a.py"])
    with pytest.raises(br.RetryOutOfTurn, match=match):
        _round(product, qa, writer, retry)
    assert writer.sent == []
    assert not (product / RECEIPT_RELPATH).exists()


@pytest.mark.parametrize("feedback", [[ORDER_ONLY], [ORDER_ONLY, "a second failed behaviour"]])
def test_retry_facts_takes_a_well_formed_outcome_of_this_build(tmp_path, feedback):
    product, _qa = _product(tmp_path, "prototype", AFTER_RETRY)
    facts = br.retry_facts(flow_run.load_flow_run(product), _outcome("RETRY", 1, feedback))
    assert facts[1:] == feedback


# --- #418 grade 1, fault 1: step 7's two calls are built from their own role settings ---


class _ScriptedTransport:
    """Answers each host from its own queue of replies; records every request."""

    def __init__(self, replies_by_host):
        self.replies = {host: list(r) for host, r in replies_by_host.items()}
        self.calls = []

    def __call__(self, url, *, json, headers, timeout):
        host = url.split("/")[2]
        self.calls.append({"host": host, "model": json["model"], "url": url})
        text = __import__("json").dumps(self.replies[host].pop(0))

        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                if "/v1/messages" in url:
                    return {"content": [{"type": "text", "text": text}]}
                return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}

        return _Resp()


def _role_env(role, provider, host, model):
    return {
        roles.setting_key(role, "PROVIDER"): provider,
        roles.setting_key(role, "BASE_URL"): f"https://{host}/v1",
        roles.setting_key(role, "MODEL"): model,
        roles.setting_key(role, "API_KEY"): f"key-{host}",
    }


@pytest.mark.parametrize(
    "writer_role,coder_role",
    [
        (("deepseek", "w-host.invalid", "w-model"), ("deepseek", "c-host.invalid", "c-model")),
        (("claude", "w2-host.invalid", "w2-model"), ("cursor", "c2-host.invalid", "c2-model")),
    ],
)
def test_step7_from_roles_calls_the_writer_and_the_coder_on_their_own_settings(
    tmp_path, writer_role, coder_role
):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=("svc/a.py", "svc/b.py"))
    env = {**_role_env("writer", *writer_role), **_role_env("coder_subagent", *coder_role)}
    w_host, c_host = writer_role[1], coder_role[1]
    post = _ScriptedTransport(
        {
            w_host: [
                {
                    "actions": [
                        {"action": "write", "path": "svc/a.py", "content": "a\n"},
                        {"action": "delegate", "paths": ["svc/b.py"], "agent": "one", "task": "t"},
                    ]
                },
                {
                    "actions": [
                        {"action": "accept", "paths": ["svc/b.py"], "agent": "one"},
                        {"action": "close", "start": START},
                    ]
                },
            ],
            c_host: [{"actions": [{"action": "write", "path": "svc/b.py", "content": "b\n"}]}],
        }
    )
    record, receipt = br.run_step7_from_roles(
        product,
        qa,
        retry=None,
        max_turns=3,
        selftest_argv=GREEN,
        timeout_s=30,
        env=env,
        post=post,
    )
    assert receipt.status == "BUILT" and record["steps"][-1]["step"] == 7
    assert [(c["host"], c["model"]) for c in post.calls] == [
        (w_host, writer_role[2]),
        (c_host, coder_role[2]),
        (w_host, writer_role[2]),
    ]


@pytest.mark.parametrize("unset", ["writer", "coder_subagent"])
def test_step7_from_roles_refuses_an_unset_role_by_name_before_any_call(tmp_path, unset):
    product, qa = _product(tmp_path, "prototype", FIRST)
    env = {
        **_role_env("writer", "deepseek", "w.invalid", "m"),
        **_role_env("coder_subagent", "deepseek", "c.invalid", "m"),
    }
    env = {k: v for k, v in env.items() if not k.startswith(f"FLOW_{unset.upper()}_")}
    post = _ScriptedTransport({})
    with pytest.raises(roles.RoleNotConfigured, match=f"role {unset}"):
        br.run_step7_from_roles(
            product,
            qa,
            retry=None,
            max_turns=3,
            selftest_argv=GREEN,
            timeout_s=30,
            env=env,
            post=post,
        )
    assert post.calls == []
    assert not (product / RECEIPT_RELPATH).exists()
