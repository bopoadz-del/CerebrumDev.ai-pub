"""Chain test of the run record: a run's step entries in, docs/FLOW_RUN.json out, read back."""
from __future__ import annotations

import json

import pytest

import app.factory.flow.flow_run as flow_run


def _entry(step, status, *names):
    return {"step": step, "status": status,
            "files": [{"file": name, "sha256": f"{step:063x}{i}"} for i, name in enumerate(names)]}


PLANNED = [(2, "written", "docs/ARCHITECT_ORDER.json"), (3, "written", "docs/BUILD_BRIEF.md"),
           (4, "written", "docs/WORK_PLAN.md")]

RUNS = [
    (
        "store_green",
        PLANNED + [(5, "approved", "docs/PLAN_REVIEW.json"), (6, "written", "QA_BRIEF.json"),
         (7, "built", "docs/BUILD_RECEIPT.json"), (8, "fail", "TESTER_RECEIPT.json", "GRADER_RECEIPT.json"),
         (7, "built", "docs/BUILD_RECEIPT.json"), (8, "pass", "TESTER_RECEIPT.json", "GRADER_RECEIPT.json"),
         (9, "store_green", "docs/STORE_GATE.json")],
    ),
    ("plan_blocked", PLANNED + [(5, "plan_blocked", "docs/PLAN_REVIEW.json")]),
]


@pytest.mark.parametrize("outcome,steps", RUNS)
def test_record_written_and_read_back(tmp_path, outcome, steps):
    build_id = flow_run.mint_build_id()
    entries = [_entry(*s) for s in steps]
    path = flow_run.write_flow_run(tmp_path, {"build_id": build_id, "outcome": outcome, "steps": entries})
    assert path == tmp_path / "docs" / "FLOW_RUN.json"
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["schema"] == "flow_run.v1"
    loaded = flow_run.load_flow_run(tmp_path)
    assert loaded == {"schema": "flow_run.v1", "build_id": build_id, "outcome": outcome, "steps": entries}


@pytest.mark.parametrize("count", [2, 5])
def test_build_ids_are_fresh_hex(count):
    ids = {flow_run.mint_build_id() for _ in range(count)}
    assert len(ids) == count
    assert all(isinstance(i, str) and len(i) == 32 and int(i, 16) >= 0 for i in ids)


BAD_RECORDS = [
    ({"outcome": "store_green", "steps": [dict(_entry(5, "approved", "a"), seed="x")]}, "keys"),
    ({"outcome": "store_green", "steps": [_entry(*s) for s in PLANNED] + [_entry(5, "approved", "a"), _entry(7, "built", "b")]},
     "step 7 cannot follow step 5"),
    ({"outcome": "running", "steps": [_entry(3, "written", "a")]}, "step 3 cannot follow step 1"),
    ({"outcome": "running", "steps": [_entry(5, "approved", "a")]}, "step 5 cannot follow step 1"),
    ({"outcome": "running", "steps": [_entry(*s) for s in PLANNED[:2]] + [_entry(5, "approved", "a")]},
     "step 5 cannot follow step 3"),
    ({"outcome": "running", "steps": [_entry(10, "x", "a")]}, "not one of"),
    ({"outcome": "running", "steps": [_entry(5, "approved")]}, "files must be a list of one or more"),
    ({"outcome": "running", "steps": [dict(_entry(5, "approved", "a"), files={"file": "a", "sha256": "0"})]},
     "files must be a list of one or more"),
    ({"outcome": "running", "steps": [dict(_entry(5, "approved", "a"), files=[{"file": "a", "sha256": "0", "criterion": "c"}])]},
     "file entry .* is not"),
    ({"outcome": "running", "steps": [dict(_entry(5, "approved", "a"), files=[{"file": "a"}])]}, "file entry .* is not"),
    ({"outcome": "running", "steps": [dict(_entry(5, "approved", "a"), files=["a"])]}, "file entry .* is not"),
    ({"outcome": "hold", "steps": []}, "outcome"),
    ({"outcome": "running", "steps": [], "build_id": ""}, "build_id"),
]


@pytest.mark.parametrize("record,reason", BAD_RECORDS)
def test_bad_record_is_refused_and_nothing_written(tmp_path, record, reason):
    record = dict({"build_id": "b" * 32}, **record)
    with pytest.raises(flow_run.FlowRunInvalid, match=reason):
        flow_run.write_flow_run(tmp_path, record)
    assert not (tmp_path / "docs" / "FLOW_RUN.json").exists()


@pytest.mark.parametrize("content,error", [
    (None, flow_run.FlowRunNotFound),
    ({"schema": "flow_run.v0", "build_id": "b", "outcome": "running", "steps": []}, flow_run.FlowRunInvalid),
    ({"schema": "flow_run.v1", "build_id": "b", "outcome": "running", "steps": [_entry(8, "x", "a")]},
     flow_run.FlowRunInvalid),
])
def test_bad_file_is_refused_on_load(tmp_path, content, error):
    if content is not None:
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "FLOW_RUN.json").write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(error):
        flow_run.load_flow_run(tmp_path)


def _steps(numbers):
    return [_entry(n, "x", "f") for n in [2, 3, 4] + numbers]


STEPS_BACK = [
    ([5], 4),
    ([5], 5),
    ([5, 6], 5),
    ([5, 6], 6),
    ([5, 6, 7, 8], 6),
    ([5, 6, 7, 8, 9], 7),
    ([5, 6, 7], 7),
]


@pytest.mark.parametrize("ran,step", STEPS_BACK)
def test_a_step_back_or_a_step_again_is_refused(tmp_path, ran, step):
    """Orders section 23, F-1: no step lower than or equal to one already run,
    except the retry 8 -> 7."""
    record = {"build_id": "b" * 32, "outcome": "running", "steps": _steps(ran + [step])}
    with pytest.raises(flow_run.FlowRunInvalid, match=f"step {step} cannot follow step {ran[-1]}"):
        flow_run.write_flow_run(tmp_path, record)
    assert not (tmp_path / "docs" / "FLOW_RUN.json").exists()


@pytest.mark.parametrize("ran", [[5, 6, 7, 8, 7], [5, 6, 7, 8, 7, 8, 9]])
def test_the_retry_8_to_7_is_the_one_step_back(tmp_path, ran):
    record = {"build_id": "c" * 32, "outcome": "running", "steps": _steps(ran)}
    flow_run.write_flow_run(tmp_path, record)
    assert [e["step"] for e in flow_run.load_flow_run(tmp_path)["steps"]] == [2, 3, 4] + ran


@pytest.mark.parametrize("max_rounds,allowed,refused", [
    (1, [5, 6, 7, 8, 9], [5, 6, 7, 8, 7]),
    (2, [5, 6, 7, 8, 7], [5, 6, 7, 8, 7, 8, 7]),
    (3, [5, 6, 7, 8, 7, 8, 7], [5, 6, 7, 8, 7, 8, 7, 8, 7]),
])
def test_step7_after_max_rounds_step8_rounds_is_refused(max_rounds, allowed, refused):
    """Orders section 24, #405 F2: the retry 8 -> 7 is capped by the max_rounds passed in."""
    flow_run.check_steps(_steps(allowed), max_rounds=max_rounds)
    with pytest.raises(flow_run.FlowRunInvalid, match=f"after {max_rounds} step-8 rounds: the run holds after {max_rounds}"):
        flow_run.check_steps(_steps(refused), max_rounds=max_rounds)


@pytest.mark.parametrize("ran,refused", [([5, 6, 7, 8, 7], False), ([5, 6, 7, 8, 7, 8, 7], True)])
def test_the_run_passes_two_rounds(tmp_path, ran, refused):
    record = {"build_id": "d" * 32, "outcome": "running", "steps": _steps(ran)}
    if refused:
        with pytest.raises(flow_run.FlowRunInvalid, match="the run holds after 2"):
            flow_run.write_flow_run(tmp_path, record)
        assert not (tmp_path / "docs" / "FLOW_RUN.json").exists()
    else:
        flow_run.write_flow_run(tmp_path, record)
        assert [e["step"] for e in flow_run.load_flow_run(tmp_path)["steps"]] == [2, 3, 4] + ran
