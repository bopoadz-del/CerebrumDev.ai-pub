"""The run record of app.factory.flow.build_receipt: stop and model-call liveness."""

import pytest

from app.factory.flow import build_receipt as br


@pytest.fixture(params=["shop", "clinic-2"])
def root(tmp_path, request):
    path = tmp_path / request.param
    path.mkdir()
    return path


@pytest.mark.parametrize("by,named", [("ana", "ana"), (None, "the owner")])
def test_a_stop_is_seen_until_it_is_cleared_and_again(root, by, named):
    br.check_stop(root)
    br.request_stop(root, by=by)
    with pytest.raises(br.OwnerStopped, match=named):
        br.check_stop(root)
    br.clear_stop(root)
    br.check_stop(root)
    br.request_stop(root, by=by)
    with pytest.raises(br.OwnerStopped):
        br.check_stop(root)


def test_a_stop_is_not_caught_as_an_ordinary_failure(root):
    br.request_stop(root)
    with pytest.raises(br.OwnerStopped):
        try:
            br.check_stop(root)
        except Exception:
            pytest.fail("a stop was caught by except Exception")


def test_model_call_liveness_follows_the_last_write(root):
    assert br.model_call_open(root) is False
    for state in (True, False, True):
        br.set_model_call(root, open=state)
        assert br.model_call_open(root) is state


@pytest.mark.parametrize("state", [True, False])
def test_the_two_facts_do_not_overwrite_each_other(root, state):
    br.request_stop(root)
    br.set_model_call(root, open=state)
    with pytest.raises(br.OwnerStopped):
        br.check_stop(root)
    br.clear_stop(root)
    assert br.model_call_open(root) is state


@pytest.mark.parametrize("sibling", ["another", "second-product"])
def test_the_record_is_outside_the_workspace_and_per_product(root, sibling):
    br.request_stop(root)
    assert root.resolve() not in br.run_record_dir(root).parents
    assert list(root.iterdir()) == []
    br.check_stop(root.parent / sibling)


@pytest.mark.parametrize("text", ["{not json", '{"requested": "yes"}'])
def test_an_unreadable_record_is_not_read_as_no_stop(root, text):
    br.request_stop(root)
    (br.run_record_dir(root) / "stop.json").write_text(text, encoding="utf-8")
    with pytest.raises(br.ReceiptInvalid, match="could not be read"):
        br.check_stop(root)
