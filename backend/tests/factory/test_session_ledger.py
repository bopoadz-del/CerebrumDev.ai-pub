"""Tests for app.factory.session_ledger (Floor-chat session ledger).

All fixtures are invented; no product/client/project names appear here.
"""

from __future__ import annotations

import json

import pytest

from app.factory.session_ledger import (
    MAX_INJECT_BYTES,
    MAX_INJECT_RECORDS,
    LedgerRecord,
    LedgerRevisionConflict,
    LedgerSchemaError,
    LedgerWriteRefused,
    SessionLedger,
    ledger_for_session,
)


def _ledger(tmp_path):
    return SessionLedger(tmp_path / "ledger")


def _append_fact(led, *, session="sess-a", account="acct-1", summary="picked intake path one",
                 subject=None, turn="turn-1", fingerprint=None):
    return led.append(
        tenant="tenant-x",
        scope="session",
        owner=session,
        kind="session_fact",
        subject={"action": "draft", "phase": "intake"} if subject is None else subject,
        summary=summary,
        turn_id=turn,
        writer="floor_pipeline.transition",
        fingerprint=fingerprint,
    )


def _append_ruling(led, *, scope, owner, authorized, summary, subject=None):
    return led.append(
        tenant="tenant-x",
        scope=scope,
        owner=owner,
        kind="ruling",
        subject=subject or {"notice_class": "kit_notice", "decision": "suppress"},
        summary=summary,
        turn_id="turn-9",
        writer="fleet_manager.turn",
        authorized=authorized,
    )


# -- write validation / scope rules ---------------------------------------

def test_platform_ruling_refused_for_ordinary_session_writer(tmp_path):
    led = _ledger(tmp_path)
    for summary in ("ruling one", "ruling two"):
        with pytest.raises(LedgerWriteRefused):
            _append_ruling(led, scope="platform", owner="", authorized=False,
                           summary=summary)


def test_platform_ruling_accepted_for_authorized_turn(tmp_path):
    led = _ledger(tmp_path)
    for summary, decision in (("suppress class a", "suppress"), ("keep class b", "keep")):
        rec = _append_ruling(
            led, scope="platform", owner="", authorized=True, summary=summary,
            subject={"notice_class": "kit_notice", "decision": decision},
        )
        assert rec.scope == "platform"


def test_session_fact_refused_outside_session_scope(tmp_path):
    led = _ledger(tmp_path)
    for scope, owner in (("account", "acct-1"), ("platform", "")):
        with pytest.raises(LedgerWriteRefused):
            led.append(
                tenant="tenant-x", scope=scope, owner=owner,
                kind="session_fact", subject={"action": "draft"},
                summary="a fact", turn_id="t1", writer="w",
                authorized=True,
            )


def test_unknown_subject_field_refused(tmp_path):
    led = _ledger(tmp_path)
    for bad in ("wording", "user_message"):
        with pytest.raises(LedgerWriteRefused):
            _append_fact(led, subject={bad: "some free text"})


def test_unknown_kind_and_scope_refused(tmp_path):
    led = _ledger(tmp_path)
    for bad_kind in ("note", "memo"):
        with pytest.raises(LedgerWriteRefused):
            led.append(
                tenant="tenant-x", scope="session", owner="sess-a",
                kind=bad_kind, subject={"action": "draft"},
                summary="x", turn_id="t", writer="w",
            )
    for bad_scope in ("global", "org"):
        with pytest.raises(LedgerWriteRefused):
            led.append(
                tenant="tenant-x", scope=bad_scope, owner="sess-a",
                kind="ruling", subject={"action": "draft"},
                summary="x", turn_id="t", writer="w", authorized=True,
            )


def test_empty_identifier_refused(tmp_path):
    led = _ledger(tmp_path)
    for bad_tenant in ("", "   "):
        with pytest.raises(LedgerWriteRefused):
            led.append(
                tenant=bad_tenant, scope="session", owner="sess-a",
                kind="session_fact", subject={"action": "draft"},
                summary="x", turn_id="t", writer="w",
            )
    for bad_owner in ("", " \t "):
        with pytest.raises(LedgerWriteRefused):
            led.append(
                tenant="tenant-x", scope="session", owner=bad_owner,
                kind="session_fact", subject={"action": "draft"},
                summary="x", turn_id="t", writer="w",
            )


def test_ledger_for_session_returns_ledger_bound_to_base_dir(tmp_path):
    for name in ("one", "two"):
        base = tmp_path / name
        led = ledger_for_session(base)
        assert isinstance(led, SessionLedger)
        _append_fact(led, summary=f"fact in {name}")
        assert led._path("tenant-x", "session", "sess-a").is_file()
        assert str(led._path("tenant-x", "session", "sess-a")).startswith(str(base))


def test_empty_subject_and_missing_provenance_refused(tmp_path):
    led = _ledger(tmp_path)
    with pytest.raises(LedgerWriteRefused):
        _append_fact(led, subject={})
    with pytest.raises(LedgerWriteRefused):
        _append_fact(led, turn="")
    with pytest.raises(LedgerWriteRefused):
        led.append(
            tenant="tenant-x", scope="session", owner="sess-a",
            kind="session_fact", subject={"action": "draft"},
            summary="x", turn_id="t", writer="",
        )


# -- isolation -------------------------------------------------------------

def test_session_records_do_not_leak_to_other_session_or_account(tmp_path):
    led = _ledger(tmp_path)
    _append_fact(led, session="sess-a", summary="alpha fact",
                 subject={"action": "draft"})
    _append_fact(led, session="sess-b", summary="beta fact",
                 subject={"action": "draft"})
    recs, _ = led.match(
        tenant="tenant-x", session_id="sess-a", account_id="acct-1",
        subject={"action": "draft"},
    )
    assert [r.summary for r in recs] == ["alpha fact"]
    recs_b, _ = led.match(
        tenant="tenant-x", session_id="sess-b", account_id="acct-2",
        subject={"action": "draft"},
    )
    assert [r.summary for r in recs_b] == ["beta fact"]


def test_tenant_isolation(tmp_path):
    led = _ledger(tmp_path)
    _append_fact(led, summary="tenant x fact")
    recs, _ = led.match(
        tenant="tenant-y", session_id="sess-a", account_id="acct-1",
        subject={"action": "draft"},
    )
    assert recs == []


def test_authorized_ruling_recurs_by_typed_subject_not_wording(tmp_path):
    led = _ledger(tmp_path)
    _append_ruling(led, scope="platform", owner="", authorized=True,
                   summary="the recurring notice class stays suppressed")
    for action in ("draft", "refine"):
        recs, _ = led.match(
            tenant="tenant-x", session_id="sess-a", account_id="acct-1",
            subject={"notice_class": "kit_notice", "action": action},
        )
        assert [r.summary for r in recs] == [
            "the recurring notice class stays suppressed"
        ]
    # a different typed subject does NOT match — matching is by typed fields
    recs, _ = led.match(
        tenant="tenant-x", session_id="sess-a", account_id="acct-1",
        subject={"notice_class": "other_class"},
    )
    assert recs == []


# -- store truth / staleness ----------------------------------------------

def test_live_store_read_wins_stale_record_excluded_and_counted(tmp_path):
    led = _ledger(tmp_path)
    _append_fact(
        led, summary="store held block alpha",
        subject={"store_read_outcome": "holdings", "action": "draft"},
        fingerprint="rev-1",
    )
    for live in ("rev-2", "rev-3"):
        recs, stale = led.match(
            tenant="tenant-x", session_id="sess-a", account_id="acct-1",
            subject={"store_read_outcome": "holdings"},
            live_fingerprints={"holdings": live},
        )
        assert recs == []
        assert stale == 1
    # same fingerprint: the record is fresh and IS returned
    recs, stale = led.match(
        tenant="tenant-x", session_id="sess-a", account_id="acct-1",
        subject={"store_read_outcome": "holdings"},
        live_fingerprints={"holdings": "rev-1"},
    )
    assert len(recs) == 1 and stale == 0


# -- injection cap / total line --------------------------------------------

def test_injection_cap_and_total_line(tmp_path):
    led = _ledger(tmp_path)
    extra = MAX_INJECT_RECORDS + 5
    for i in range(extra):
        _append_fact(led, summary=f"fact number {i}",
                     subject={"action": "draft"}, turn=f"t{i}")
    block = led.injection_block(
        tenant="tenant-x", session_id="sess-a", account_id="acct-1",
        subject={"action": "draft"},
    )
    lines = block.splitlines()
    assert lines[0] == (
        f"LEDGER: you hold {MAX_INJECT_RECORDS} of {extra} matching records"
        " (0 stale excluded)."
    )
    assert len(lines) - 1 == MAX_INJECT_RECORDS
    assert len(block.encode("utf-8")) <= MAX_INJECT_BYTES


def test_injection_byte_cap_with_long_summaries(tmp_path):
    led = _ledger(tmp_path)
    for i in range(MAX_INJECT_RECORDS):
        _append_fact(led, summary=("long summary %02d " % i) + "x" * 380,
                     subject={"action": "draft"}, turn=f"t{i}")
    block = led.injection_block(
        tenant="tenant-x", session_id="sess-a", account_id="acct-1",
        subject={"action": "draft"},
    )
    assert len(block.encode("utf-8")) <= MAX_INJECT_BYTES
    held = int(block.splitlines()[0].split("you hold ")[1].split(" of")[0])
    assert held < MAX_INJECT_RECORDS


def test_injection_empty_match_still_states_total(tmp_path):
    led = _ledger(tmp_path)
    for action in ("draft", "refine"):
        block = led.injection_block(
            tenant="tenant-x", session_id="sess-a", account_id="acct-1",
            subject={"action": action},
        )
        assert block == "LEDGER: you hold 0 of 0 matching records (0 stale excluded)."


# -- storage integrity ------------------------------------------------------

def test_concurrent_revision_conflict_refused(tmp_path):
    led = _ledger(tmp_path)
    _append_fact(led, summary="first")
    path = led._path("tenant-x", "session", "sess-a")
    state = led._read_file(path)
    # a second writer lands between our read and our write
    _append_fact(led, summary="second", turn="t2")
    with pytest.raises(LedgerRevisionConflict):
        led._write_file(path, state, expect_revision=state.revision)


def test_full_replace_by_id_supersedes_old_record(tmp_path):
    led = _ledger(tmp_path)
    old = _append_fact(led, summary="old choice")
    new = led.append(
        tenant="tenant-x", scope="session", owner="sess-a",
        kind="session_fact", subject={"action": "draft"},
        summary="new choice", turn_id="t2", writer="w", replaces=old.id,
    )
    recs, _ = led.match(
        tenant="tenant-x", session_id="sess-a", account_id="acct-1",
        subject={"action": "draft"},
    )
    assert [r.id for r in recs] == [new.id]
    with pytest.raises(LedgerWriteRefused):
        led.append(
            tenant="tenant-x", scope="session", owner="sess-a",
            kind="session_fact", subject={"action": "draft"},
            summary="again", turn_id="t3", writer="w", replaces="no-such-id",
        )


def test_soft_delete_removes_from_match_and_injection(tmp_path):
    led = _ledger(tmp_path)
    rec = _append_fact(led, summary="to be deleted")
    _append_fact(led, summary="kept", turn="t2")
    led.soft_delete(tenant="tenant-x", scope="session", owner="sess-a",
                    record_id=rec.id)
    recs, _ = led.match(
        tenant="tenant-x", session_id="sess-a", account_id="acct-1",
        subject={"action": "draft"},
    )
    assert [r.summary for r in recs] == ["kept"]
    with pytest.raises(LedgerWriteRefused):
        led.soft_delete(tenant="tenant-x", scope="session", owner="sess-a",
                        record_id="no-such-id")


def test_schema_version_mismatch_refused_at_read(tmp_path):
    led = _ledger(tmp_path)
    _append_fact(led)
    path = led._path("tenant-x", "session", "sess-a")
    raw = json.loads(path.read_text(encoding="utf-8"))
    for bad_version in (0, 99):
        raw["schema_version"] = bad_version
        path.write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(LedgerSchemaError):
            led.match(
                tenant="tenant-x", session_id="sess-a", account_id="acct-1",
                subject={"action": "draft"},
            )


def test_record_from_dict_schema_version_mismatch_refused(tmp_path):
    led = _ledger(tmp_path)
    rec = _append_fact(led)
    raw = rec.to_dict()
    for bad_version in (0, 99):
        raw["schema_version"] = bad_version
        with pytest.raises(LedgerSchemaError):
            LedgerRecord.from_dict(raw)


def test_atomic_write_leaves_no_tmp_files(tmp_path):
    led = _ledger(tmp_path)
    for i in range(3):
        _append_fact(led, summary=f"fact {i}", turn=f"t{i}")
    leftovers = list((tmp_path / "ledger").rglob("*.tmp"))
    assert leftovers == []
    path = led._path("tenant-x", "session", "sess-a")
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["revision"] == 3
    assert len(raw["records"]) == 3
