"""The Architect is asked again for the answers he said guard people that still have no story."""
import json

import pytest

from app.factory.flow import qa_brief
from tests.factory.flow import audited_products as running
from tests.factory.flow.audited_products import NAMES
from tests.factory.flow.build_root import second_time
from tests.factory.flow.plan_review_fixtures import Scripted
from tests.factory.flow.test_stories_of_the_second_time import _root


def _again(reply, story_id, tries):
    return json.loads(json.dumps({**reply["stories"][0], "id": story_id, "tries": tries}))


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("count, refused", [(12, False), (13, True)])
def test_twelve_is_the_most_in_one_reply(tmp_path, monkeypatch, name, count, refused):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"] = [_again(reply, f"s{n}", []) for n in range(count)]
    if refused:
        with pytest.raises(qa_brief.QaError, match="13 stories in one reply; at most 12"):
            qa_brief.check_qa_reply(reply, qa_brief.coverage_targets(qa_brief.architect_order.load_order(root), "prototype"), plan=qa_brief.work_plan.parse_plan((root / qa_brief.work_plan.PLAN_JSON_RELPATH).read_bytes()))
    else:
        qa_brief.write_qa_brief(root, qa, Scripted([reply]), build_id=running.BUILD, reply_returns=0)
        assert len(qa_brief.load_qa_brief(qa).stories) == 12


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("count, kept", [(13, 12), (15, 12)])
def test_of_a_reply_with_too_many_the_first_twelve_are_kept(tmp_path, monkeypatch, name, count, kept):
    root, qa, reply, _ = _root(tmp_path, monkeypatch, name, second_time())
    reply["stories"] = [_again(reply, f"s{n}", []) for n in range(count)]
    seat = Scripted([reply, reply])
    qa_brief.write_qa_brief(root, qa, seat, build_id=running.BUILD, reply_returns=1)
    assert [story.id for story in qa_brief.load_qa_brief(qa).stories] == [f"s{n}" for n in range(kept)]
    assert f"{count} stories in one reply; at most 12" in seat.prompts[1][-1]["content"]
