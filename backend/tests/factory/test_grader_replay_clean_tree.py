"""FG-1 on the FG-3 replay harness: the composed tree the replay tests grade.

The tree is composed by the Factory's own code (the CLONER's vendoring from
the pinned Store, every registered stamp) plus an invented writer layer, and
graded through ``RoleRunner._writer_grader`` with the grader on. The harness
records which layer wrote each path by digest diff, independently of the
grader's own provenance read, so the two are checked against each other.

Corrects #119: the grader no longer reads the spelling of any file, so no
finding names a file in any layer. Certification of a clean tree is held by
``test_grader_replay_certifies.py``.

Nothing here names a product, capability, block, stamped file or literal:
every path and literal is read from the composed tree or its grade record.
"""

from __future__ import annotations

import pytest

from tests.factory import grader_replay as gr


@pytest.fixture(scope="module")
def composed(tmp_path_factory):
    from tests.factory.store_paths import store_root

    store = store_root()
    cache = {}
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("FACTORY_CODER_ENABLED", "0")
        for case in gr.CASES:
            cache[case] = gr.compose_case(case, tmp_path_factory.mktemp(f"compose-{case}"), store)
    return cache


@pytest.fixture()
def tree(composed, tmp_path, request, monkeypatch):
    monkeypatch.setenv("FACTORY_CODER_ENABLED", "0")
    return composed[request.param].copy_to(tmp_path / "graded")


def _plant(tree, rel, literal):
    path = tree.root / rel
    planted = f"\n_GRADER_REPLAY_PLANTED = {literal!r}\n"
    path.write_text(path.read_text(encoding="utf-8") + planted, encoding="utf-8")


def client_brief(tree, *extra):
    """An invented user brief: the blueprint's summary plus a client identity
    minted at test time, and any ``extra`` sentences (FG-4: brief literals
    come from what the user supplied, never from the blueprint's own
    identity)."""
    import uuid

    from app.factory.blueprint import load_blueprint

    summary = str(load_blueprint(tree.blueprint_path).summary or "")
    return "\n".join((summary, f"Bill the work to acct_{uuid.uuid4().hex[:10]}.", *extra))


def _a_py(tree, layer, within=None):
    """The largest module the layer wrote (a real block or stamp body, not a
    package marker). ``within`` restricts it to paths a stamp OWNS: a GAP
    file the writer changes is the writer's by contract."""
    paths = [rel for rel in tree.paths(layer) if rel.endswith(".py") and (within is None or rel in within)]
    assert paths, f"the composed tree has no {layer} module"
    return max(paths, key=lambda rel: ((tree.root / rel).stat().st_size, rel))


def _file_rows(replay):
    """Every hardwiring row that names a file or a literal (the old text
    rules' shape)."""
    hard = replay.grade.get("hardwiring") or {}
    return [f for f in hard.get("findings") or [] if "file" in f or "literals" in f]


@pytest.mark.parametrize("tree", list(gr.CASES), indirect=True)
@pytest.mark.parametrize("said", ['The site is "wing {tag} annex".', "Bill the {tag} account to the harbour office."])
def test_words_the_brief_states_are_no_finding_in_any_layer(tree, monkeypatch, said):
    """Corrects #119, on the real grade path: words the customer's brief
    states, planted in a vendored, a stamped and a writer-written module,
    are no finding: the two-dataset section ran clean and the tree, which
    the same planting failed before, certifies."""
    import uuid

    from app.factory.build.stamp_registry import owned_paths

    sentence = said.format(tag=uuid.uuid4().hex[:6])
    supplied = client_brief(tree, sentence)
    identity = next(t.strip(".") for t in supplied.split() if t.startswith("acct_"))
    vendored, stamped = _a_py(tree, gr.VENDORED), _a_py(tree, gr.STAMPED, set(owned_paths()))
    planted = "app/writer_planted_constant.py"
    for rel in (vendored, stamped):
        _plant(tree, rel, identity)
    tree.write_writer_file(planted, f"PLANTED = {identity!r}" + chr(10) + f"SAID = {sentence!r}" + chr(10))

    replay = gr.grade(tree, monkeypatch, supplied=supplied)
    assert _file_rows(replay) == [], _file_rows(replay)
    hard = replay.grade.get("hardwiring") or {}
    assert hard.get("ran") is True and hard.get("clean") is True, hard
    assert replay.certified, getattr(replay.verdict, "items", None)
    assert replay.grade.get("certified") is True
