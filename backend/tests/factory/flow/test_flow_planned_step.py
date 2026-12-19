"""``app.factory.flow.runner.planned_step``: steps 2 to 4 run one at a time,
each from what the step before it wrote, with scripted Architect and Writer
models on a real Store folder."""

from __future__ import annotations

import pytest

from app.factory.flow.runner import UnknownStep, planned_step
from tests.factory.flow.test_flow_step4_writer import LEVELS, PLAN, Scripted, _chat_brief, _order, store_root  # noqa: F401


@pytest.mark.parametrize("level", LEVELS)
def test_steps_2_to_4_run_one_at_a_time_each_writing_its_one_file(tmp_path, store_root, level):  # noqa: F811
    ws = tmp_path / "ws"
    architect, writer = Scripted(_order(level)), Scripted(PLAN)
    paths = [
        planned_step(step, _chat_brief(level), workspace=ws, store_root=store_root,
                     architect_llm=architect, writer_llm=writer)
        for step in (2, 3, 4)
    ]
    assert [p.relative_to(ws).as_posix() for p in paths] == [
        "docs/ARCHITECT_ORDER.json", "docs/BUILD_BRIEF.md", "docs/WORK_PLAN.md"
    ]
    assert (len(architect.seen), len(writer.seen)) == (1, 1)


@pytest.mark.parametrize("step", [1, 5])
def test_a_step_that_is_not_planned_is_refused(tmp_path, store_root, step):  # noqa: F811
    with pytest.raises(UnknownStep):
        planned_step(step, _chat_brief(LEVELS[0]), workspace=tmp_path, store_root=store_root,
                     architect_llm=None, writer_llm=None)


@pytest.mark.parametrize("level", LEVELS)
def test_step3_reads_the_order_step2_wrote_without_asking_the_architect(tmp_path, store_root, level):  # noqa: F811
    ws = tmp_path / "ws"
    planned_step(2, _chat_brief(level), workspace=ws, store_root=store_root,
                 architect_llm=Scripted(_order(level)), writer_llm=None)
    brief = planned_step(3, {}, workspace=ws, store_root=store_root, architect_llm=None, writer_llm=None)
    assert "Visita" in brief.read_text(encoding="utf-8")
