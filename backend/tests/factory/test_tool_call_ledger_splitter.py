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


# --- Correction bars: excerpt cap, telemetry, warn mode, staleness ---------

import os  # noqa: E402

from app.factory.claim_splitter import (  # noqa: E402
    DECISION_HEDGE,
    DECISION_PASS,
    DECISION_REJECT,
    DECISION_WOULD_BLOCK,
    GATE_FLOOR_CLAIM_SPLITTER,
    MODE_ENFORCE,
    MODE_WARN,
    REASON_BACKED,
    REASON_NO_POINTER,
    REASON_POINTER_STALE,
    REASON_VALUE_NOT_MATCHED,
    SplitterContext,
    gate_mode,
)

TWO_KB = 2048


@pytest.mark.parametrize("size", [TWO_KB + 1, TWO_KB * 3])
def test_result_over_2kb_is_bounded_to_excerpt_cap(size):
    led = _ledger()
    head = "alpha-head-value"
    tail = "omega-tail-value"
    body = head + "x" * (size - len(head) - len(tail)) + tail
    rec = led.record("log_tail", {"run": 47}, body)
    assert len(body) >= TWO_KB
    assert len(rec.result_excerpt) == MAX_RESULT_EXCERPT_CHARS
    # Only the bounded excerpt is matched: the head value backs a claim,
    # the tail value (beyond the excerpt) does not.
    assert led.supports(rec.call_id, head)
    assert not led.supports(rec.call_id, tail)


def test_excerpt_cap_is_within_2kb_ceiling():
    assert MAX_RESULT_EXCERPT_CHARS <= TWO_KB


# --- Telemetry --------------------------------------------------------------


def _collect():
    events = []
    return events, events.append


@pytest.mark.parametrize(
    "claim_text,state,expected_decision,expected_reason",
    [
        ("PR 47 merged.", "MERGED", DECISION_PASS, REASON_BACKED),
        ("PR 47 merged.", "RUNNING", DECISION_HEDGE, REASON_VALUE_NOT_MATCHED),
    ],
)
def test_telemetry_event_per_decision_with_all_fields(
    claim_text, state, expected_decision, expected_reason
):
    led = _ledger()
    rec = led.record("run_status", {"run": 47}, {"state": state})
    events, sink = _collect()
    ctx = SplitterContext(model_version="mv-test", brief_sha="briefsha123")
    split_segments(
        [
            Segment(
                kind=KIND_STATE_CLAIM,
                text=claim_text,
                pointers=(rec.call_id,),
                asserted_values=("MERGED",),
            )
        ],
        led,
        context=ctx,
        telemetry=sink,
    )
    (event,) = events
    assert event == {
        "gate_id": GATE_FLOOR_CLAIM_SPLITTER,
        "role": "floor_chat",
        "decision": expected_decision,
        "reason_code": expected_reason,
        "hedge_count": 0 if expected_decision == DECISION_PASS else 1,
        "backed_claim_count": 1 if expected_decision == DECISION_PASS else 0,
        "tool_call_count": 1,
        "turn_id": "turn-1",
        "model_version": "mv-test",
        "brief_sha": "briefsha123",
        "mode": MODE_ENFORCE,
    }


@pytest.mark.parametrize("state", ["MERGED", "RUNNING"])
def test_telemetry_one_event_per_segment_two_inputs(state):
    led = _ledger()
    rec = led.record("run_status", {"run": 47}, {"state": state})
    events, sink = _collect()
    split_segments(
        [
            Segment(
                kind=KIND_STATE_CLAIM,
                text=f"PR 47 is {state}.",
                pointers=(rec.call_id,),
                asserted_values=(state,),
            ),
            Segment(kind=KIND_STATE_CLAIM, text="Queue is empty."),
            Segment(kind=KIND_SUGGESTION_OR_QUESTION, text="Ship it?"),
        ],
        led,
        telemetry=sink,
    )
    assert [e["decision"] for e in events] == [
        DECISION_PASS,
        DECISION_HEDGE,
        DECISION_PASS,
    ]
    assert events[1]["reason_code"] == REASON_NO_POINTER
    assert [e["tool_call_count"] for e in events] == [1, 1, 1]


@pytest.mark.parametrize("bad_kind", ["musing", "aside"])
def test_telemetry_reject_event_on_malformed_segment(bad_kind):
    led = _ledger()
    events, sink = _collect()
    with pytest.raises(ClaimSplitterError):
        split_segments([Segment(kind=bad_kind, text="x")], led, telemetry=sink)
    (event,) = events
    assert event["decision"] == DECISION_REJECT


def test_no_telemetry_sink_still_splits():
    led = _ledger()
    (out,) = split_segments([Segment(kind=KIND_STATE_CLAIM, text="x")], led)
    assert out.hedged


# --- Rollback: per-gate warn/enforce mode -----------------------------------


@pytest.mark.parametrize("gate", ["any_gate_a", "any_gate_b"])
def test_gate_without_opt_in_refuses_warn_mode(gate):
    # A gate that does not pass warn_allowed=True always enforces, whatever
    # the environment says — the never-warn property is structural.
    env = {f"GATE_MODE_{gate.upper()}": "warn"}
    assert gate_mode(gate, env) == MODE_ENFORCE
    assert gate_mode(gate, env, warn_allowed=True) == MODE_WARN


@pytest.mark.parametrize(
    "value,expected",
    [
        ("warn", MODE_WARN),
        ("enforce", MODE_ENFORCE),
        ("", MODE_ENFORCE),
        ("WARN ", MODE_WARN),
        ("off", MODE_ENFORCE),
    ],
)
def test_gate_mode_resolution(value, expected):
    env = {"GATE_MODE_FLOOR_CLAIM_SPLITTER": value}
    assert gate_mode(GATE_FLOOR_CLAIM_SPLITTER, env, warn_allowed=True) == expected
    assert gate_mode(GATE_FLOOR_CLAIM_SPLITTER, {}, warn_allowed=True) == MODE_ENFORCE


@pytest.mark.parametrize(
    "claim_text", ["PR 47 merged.", "The deploy succeeded."]
)
def test_warn_mode_still_renders_hedge_and_logs_would_block(claim_text):
    led = _ledger()
    seg = Segment(kind=KIND_STATE_CLAIM, text=claim_text)
    (enforce_out,) = split_segments([seg], led, env={})
    events, sink = _collect()
    (warn_out,) = split_segments(
        [seg],
        led,
        telemetry=sink,
        env={"GATE_MODE_FLOOR_CLAIM_SPLITTER": "warn"},
    )
    # Hedge substitution is never disabled: identical rendered output.
    assert warn_out.text == enforce_out.text
    assert warn_out.hedged and not warn_out.backed
    (event,) = events
    assert event["decision"] == DECISION_WOULD_BLOCK
    assert event["mode"] == MODE_WARN
    assert event["hedge_count"] == 1


@pytest.mark.parametrize(
    "run_id,state",
    [(47, "MERGED"), (48, "RUNNING")],
)
def test_warn_mode_backed_claim_still_passes(run_id, state):
    led = _ledger()
    rec = led.record("run_status", {"run": run_id}, {"state": state})
    events, sink = _collect()
    (out,) = split_segments(
        [
            Segment(
                kind=KIND_STATE_CLAIM,
                text=f"PR {run_id} is {state}.",
                pointers=(rec.call_id,),
                asserted_values=(state,),
            )
        ],
        led,
        telemetry=sink,
        env={"GATE_MODE_FLOOR_CLAIM_SPLITTER": "warn"},
    )
    assert out.backed and not out.hedged
    assert events[0]["decision"] == DECISION_PASS
    assert events[0]["mode"] == MODE_WARN


@pytest.mark.parametrize("gate", ["floor_claim_splitter", "another_gate"])
def test_gate_mode_reads_process_env(monkeypatch, gate):
    key = f"GATE_MODE_{gate.upper()}"
    monkeypatch.setenv(key, "warn")
    assert gate_mode(gate, warn_allowed=True) == MODE_WARN
    monkeypatch.delenv(key)
    assert gate_mode(gate, warn_allowed=True) == MODE_ENFORCE
    assert os.environ.get(key) is None


# --- Stale fingerprints ------------------------------------------------------


@pytest.mark.parametrize("stored,current", [("fp-a", "fp-b"), ("fp-1", "fp-2")])
def test_stale_fingerprint_excludes_fact_and_counts(stored, current):
    led = _ledger()
    rec = led.record(
        "read_doc", {"path": "spec"}, {"status": "SIGNED"}, fingerprint=stored
    )
    assert led.refresh_fingerprint(rec.call_id, stored)
    assert not led.is_stale(rec.call_id)
    assert not led.refresh_fingerprint(rec.call_id, current)
    assert led.is_stale(rec.call_id)
    assert led.stale_count == 1
    # Stale facts no longer back a claim even though the excerpt matches.
    assert not led.supports(rec.call_id, "SIGNED")
    seg = Segment(
        kind=KIND_STATE_CLAIM,
        text="The spec is signed.",
        pointers=(rec.call_id,),
        asserted_values=("SIGNED",),
    )
    events, sink = _collect()
    (out,) = split_segments([seg], led, telemetry=sink)
    assert out.hedged and not out.backed
    assert events[0]["reason_code"] == REASON_POINTER_STALE


@pytest.mark.parametrize("value", ["STABLE", "PENDING"])
def test_record_without_fingerprint_never_stale(value):
    led = _ledger()
    rec = led.record("run_status", {"run": 47}, {"state": value})
    assert led.refresh_fingerprint(rec.call_id, "anything")
    assert not led.is_stale(rec.call_id)
    assert led.stale_count == 0
    assert led.supports(rec.call_id, value)


@pytest.mark.parametrize("value", ["1", "42"])
def test_fresh_pointer_backs_claim_even_when_sibling_is_stale(value):
    led = _ledger()
    stale = led.record("read_doc", {"path": "a"}, {"v": value}, fingerprint="fp-old")
    fresh = led.record("read_doc", {"path": "b"}, {"v": value}, fingerprint="fp-new")
    led.refresh_fingerprint(stale.call_id, "fp-changed")
    assert led.refresh_fingerprint(fresh.call_id, "fp-new")
    seg = Segment(
        kind=KIND_STATE_CLAIM,
        text=f"The value is {value}.",
        pointers=(stale.call_id, fresh.call_id),
        asserted_values=(value,),
    )
    (out,) = split_segments([seg], led)
    assert out.backed and not out.hedged
    assert out.backing_call_ids == (fresh.call_id,)
    assert led.stale_count == 1
