"""A product is handed over as files of its own (``flow.own_files``): links and second
names send the build back to the Writer, and the Factory's own files are written past them."""

from __future__ import annotations

import subprocess

import pytest

from app.factory.build import builds_push, platform_branch
from app.factory.flow import build_round, own_files


def _link(path, to):
    try:
        path.symlink_to(to, target_is_directory=to.is_dir())
    except OSError:
        pytest.skip(reason="this machine makes no links")


@pytest.mark.parametrize("way,named", [("none", []), ("link", ["app/b.py"]), ("folder", ["more"]), ("second", ["a.py", "app/c.py"]), ("tool", [])])
def test_every_link_and_second_name_is_found_and_the_round_is_not_closed(tmp_path, way, named):
    root = tmp_path / "product"
    (root / "app").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "node_modules").mkdir()
    (root / "a.py").write_text("A = 1", encoding="utf-8")
    (tmp_path / "outside").mkdir()
    if way == "second":
        (root / "app" / "c.py").hardlink_to(root / "a.py")
    elif way != "none":
        where, to = {"link": (root / "app" / "b.py", root / "a.py"), "folder": (root / "more", tmp_path / "outside"),
                     "tool": (root / "node_modules" / "x", tmp_path / "outside")}[way]
        _link(where, to)
    assert own_files.not_its_own(root, build_round.WORKSPACE_DIRS) == named
    if named:
        with pytest.raises(build_round.WorkerPassNotBuilt, match=named[0]):
            build_round._refuse_links(root)
    else:
        build_round._refuse_links(root)


@pytest.mark.parametrize("stands", ["link", "folder", "file", "nothing"])
def test_way_is_made_for_a_file_of_the_factorys_and_nothing_outside_is_touched(tmp_path, stands):
    outside, place = tmp_path / "outside.json", tmp_path / "place.json"
    outside.write_text("theirs", encoding="utf-8")
    if stands == "link":
        _link(place, outside)
    elif stands == "folder":
        (place / "deep").mkdir(parents=True)
    elif stands == "file":
        place.write_text("ours", encoding="utf-8")
    own_files.make_way(place)
    assert place.is_file() is (stands == "file") and not place.is_dir()
    place.write_text("new", encoding="utf-8")
    assert outside.read_text(encoding="utf-8") == "theirs"


@pytest.mark.parametrize("run,error", [
    (lambda cwd: builds_push._default_run_git(["push", "https://x-access-token:the-key@host/r.git"], cwd=cwd), builds_push.BuildsPushError),
    (lambda cwd: platform_branch._git(["push", "https://x-access-token:the-key@host/r.git"], cwd), platform_branch.PlatformBranchError)])
def test_a_git_call_that_ran_out_of_time_does_not_repeat_the_key(tmp_path, monkeypatch, run, error):
    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(error, match="git push timed out after 600s") as said:
        run(tmp_path)
    assert "the-key" not in str(said.value) and said.value.__suppress_context__
