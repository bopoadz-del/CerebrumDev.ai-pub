"""Tests for the Phase 2 ToolCallLedger + claim splitter (plan tests b–h)."""

import pytest

from app.factory.claim_splitter import (
    KIND_LEDGER_FACT,
    KIND_STATE_CLAIM,
    KIND_SUGGESTION_OR_QUESTION,
    ClaimSplitterError,
    Segment,
    split_segments,
)
from app.factory.tool_call_ledger import (
    MAX_RESULT_EXCERPT_CHARS,
    PriorTurnCallError,
    ToolCallLedger,
    ToolCallLedgerError,
    UnknownCallError,
)


def _ledger(turn="turn-1"):
    return ToolCallLedger(turn_id=turn)


# --- ToolCallLedger -------------------------------------------------------


@pytest.mark.parametrize(
    "tool_a,tool_b",
    [("run_status", "queue_state"), ("test_result", "log_tail")],
)
def test_record_mints_one_unique_id_per_call(tool_a, tool_b):
    led = _ledger()
    a = led.record(tool_a, {"run": 47}, {"state": "RUNNING"})
    b = led.record(tool_b, {"run": 48}, {"state": "MERGED"})
    assert a.call_id != b.call_id
    assert [r.call_id for r in led.records()] == [a.call_id, b.call_id]


def test_record_rejects_empty_tool_name():
    led = _ledger()
    with pytest.raises(ToolCallLedgerError):
        led.record("", {"run": 47}, {"state": "RUNNING"})
    with pytest.raises(ToolCallLedgerError):
        led.record("   ", {"run": 47}, {"state": "RUNNING"})


def test_empty_turn_id_refused():
    with pytest.raises(ToolCallLedgerError):
        ToolCallLedger(turn_id="")
    with pytest.raises(ToolCallLedgerError):
        ToolCallLedger(turn_id="  ")


def test_resolve_unknown_id_raises():
    led = _ledger()
    with pytest.raises(UnknownCallError):
        led.resolve("deadbeef" * 4)
    with pytest.raises(UnknownCallError):
        led.resolve("")


def test_resolve_prior_turn_id_raises():
    led = _ledger(turn="turn-1")
    rec = led.record("queue_state", {"queue": "ci"}, {"depth": 3})
    with pytest.raises(PriorTurnCallError):
        led.resolve(rec.call_id, turn_id="turn-2")


@pytest.mark.parametrize(
    "run_a,run_b,state_a,state_c",
    [(47, 48, "RUNNING", "MERGED"), (7, 9, "QUEUED", "FAILED")],
)
def test_digests_differ_for_different_params_and_results(run_a, run_b, state_a, state_c):
    led = _ledger()
    a = led.record("run_status", {"run": run_a}, {"state": state_a})
    b = led.record("run_status", {"run": run_b}, {"state": state_a})
    c = led.record("run_status", {"run": run_a}, {"state": state_c})
    assert a.params_digest != b.params_digest
    assert a.result_digest != c.result_digest
    assert a.result_digest == b.result_digest


@pytest.mark.parametrize("multiplier", [2, 5])
def test_excerpt_is_bounded(multiplier):
    led = _ledger()
    rec = led.record("log_tail", {"run": 47}, "x" * (MAX_RESULT_EXCERPT_CHARS * multiplier))
    assert len(rec.result_excerpt) == MAX_RESULT_EXCERPT_CHARS


@pytest.mark.parametrize("line", ["plain log line", "second run: ok"])
def test_excerpt_keeps_str_results_unquoted(line):
    led = _ledger()
    rec = led.record("log_tail", {"run": 47}, line)
    assert rec.result_excerpt == line
    rec2 = led.record("run_status", {"run": 48}, {"state": "MERGED"})
    assert '"state": "MERGED"' in rec2.result_excerpt


def test_supports_string_match_two_inputs():
    led = _ledger()
    rec = led.record("run_status", {"run": 47}, {"state": "RUNNING", "sha": "abc123"})
    assert led.supports(rec.call_id, "RUNNING")
    assert led.supports(rec.call_id, "abc123")
    assert not led.supports(rec.call_id, "MERGED")
    assert not led.supports(rec.call_id, "")


# --- Claim splitter -------------------------------------------------------


def test_b_unbacked_state_claim_zero_reads_blocked():
    led = _ledger()
    seg = Segment(kind=KIND_STATE_CLAIM, text="PR 47 is green.")
    (out,) = split_segments([seg], led)
    assert out.hedged and not out.backed
    assert "no same-turn read" in out.text
    assert "PR 47 is green." not in out.text


@pytest.mark.parametrize(
    "run_id,state,claim_text",
    [(47, "MERGED", "PR 47 merged."), (48, "RUNNING", "PR 48 is running.")],
)
def test_c_tool_backed_claim_plus_unhedged_question_passes(run_id, state, claim_text):
    led = _ledger()
    rec = led.record("run_status", {"run": run_id}, {"state": state})
    segs = [
        Segment(
            kind=KIND_STATE_CLAIM,
            text=claim_text,
            pointers=(rec.call_id,),
            asserted_values=(state,),
        ),
        Segment(kind=KIND_SUGGESTION_OR_QUESTION, text="Want the diff summary?"),
    ]
    out = split_segments(segs, led)
    assert out[0].backed and not out[0].hedged
    assert out[0].text == claim_text
    assert out[1].kind == KIND_SUGGESTION_OR_QUESTION
    assert out[1].text == "Want the diff summary?" and not out[1].hedged


def test_d_claim_backed_only_by_prior_turn_read_blocked():
    prior = _ledger(turn="turn-1")
    rec = prior.record("run_status", {"run": 47}, {"state": "MERGED"})
    current = _ledger(turn="turn-2")
    seg = Segment(
        kind=KIND_STATE_CLAIM,
        text="PR 47 merged.",
        pointers=(rec.call_id,),
        asserted_values=("MERGED",),
    )
    (out,) = split_segments([seg], current)
    assert out.hedged and not out.backed


def test_e_negated_claim_with_no_same_turn_read_blocked():
    led = _ledger()
    seg = Segment(
        kind=KIND_STATE_CLAIM,
        text="The deploy did not fail.",
        claim_form="negated",
    )
    (out,) = split_segments([seg], led)
    assert out.hedged and not out.backed


def test_f_parametric_claim_with_no_pointer_blocked():
    led = _ledger()
    seg = Segment(
        kind=KIND_STATE_CLAIM,
        text="Every queued run is older than 5 minutes.",
        claim_form="parametric",
    )
    (out,) = split_segments([seg], led)
    assert out.hedged and not out.backed


@pytest.mark.parametrize(
    "run_id,state,sha",
    [(47, "MERGED", "abc123"), (52, "RUNNING", "def456")],
)
def test_h_two_claims_sharing_one_pointer_both_pass(run_id, state, sha):
    led = _ledger()
    rec = led.record("run_status", {"run": run_id}, {"state": state, "sha": sha})
    segs = [
        Segment(
            kind=KIND_STATE_CLAIM,
            text=f"PR {run_id} is {state}.",
            pointers=(rec.call_id,),
            asserted_values=(state,),
        ),
        Segment(
            kind=KIND_STATE_CLAIM,
            text=f"The head is {sha}.",
            pointers=(rec.call_id,),
            asserted_values=(sha,),
        ),
    ]
    out = split_segments(segs, led)
    assert all(s.backed and not s.hedged for s in out)
    assert out[0].backing_call_ids == out[1].backing_call_ids == (rec.call_id,)


def test_asserted_value_not_in_excerpt_is_hedged():
    led = _ledger()
    rec = led.record("run_status", {"run": 47}, {"state": "RUNNING"})
    seg = Segment(
        kind=KIND_STATE_CLAIM,
        text="PR 47 merged.",
        pointers=(rec.call_id,),
        asserted_values=("MERGED",),
    )
    (out,) = split_segments([seg], led)
    assert out.hedged and not out.backed
    assert "run_status" in out.text  # hedge names what was checked


def test_hedge_names_checked_tool_two_inputs():
    led = _ledger()
    rec = led.record("queue_state", {"queue": "ci"}, {"depth": 3})
    seg = Segment(
        kind=KIND_STATE_CLAIM,
        text="The queue is empty.",
        pointers=(rec.call_id,),
        asserted_values=("empty",),
    )
    (out,) = split_segments([seg], led)
    assert "checked queue_state" in out.text


def test_ledger_fact_requires_record_id_and_origin():
    led = _ledger()
    ok = Segment(
        kind=KIND_LEDGER_FACT,
        text="Ruling R-12 pinned the store sha.",
        ledger_record_id="rec-12",
        origin_class="operator",
    )
    (out,) = split_segments([ok], led)
    assert out.ledger_sourced and out.backed
    with pytest.raises(ClaimSplitterError):
        split_segments(
            [Segment(kind=KIND_LEDGER_FACT, text="x", origin_class="operator")], led
        )
    with pytest.raises(ClaimSplitterError):
        split_segments(
            [
                Segment(
                    kind=KIND_LEDGER_FACT,
                    text="x",
                    ledger_record_id="rec-12",
                    origin_class="model_prose",
                )
            ],
            led,
        )


def test_unknown_segment_kind_and_claim_form_refused():
    led = _ledger()
    with pytest.raises(ClaimSplitterError):
        split_segments([Segment(kind="musing", text="x")], led)
    with pytest.raises(ClaimSplitterError):
        split_segments(
            [Segment(kind=KIND_STATE_CLAIM, text="x", claim_form="maybe")], led
        )


def test_backed_claims_are_not_blanket_hedged():
    led = _ledger()
    r1 = led.record("run_status", {"run": 47}, {"state": "MERGED"})
    r2 = led.record("test_result", {"suite": "factory"}, {"passed": 59})
    segs = [
        Segment(
            kind=KIND_STATE_CLAIM,
            text="PR 47 merged.",
            pointers=(r1.call_id,),
            asserted_values=("MERGED",),
        ),
        Segment(
            kind=KIND_STATE_CLAIM,
            text="59 factory tests passed.",
            pointers=(r2.call_id,),
            asserted_values=("59",),
        ),
        Segment(kind=KIND_SUGGESTION_OR_QUESTION, text="Continue to Phase 3?"),
    ]
    out = split_segments(segs, led)
    assert not any(s.hedged for s in out)
