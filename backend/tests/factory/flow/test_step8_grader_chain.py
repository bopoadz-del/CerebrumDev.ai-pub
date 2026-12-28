"""Chain tests for step 8's Grader (grader.py): files read from a real product
folder, a scripted reply standing in for the model, the receipt read back from
disk. ``collect_evidence``, ``grading_messages``, ``_check_reply`` and
``run_grading`` are each named here."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

import pytest

import app.factory.flow.grader as grader
import app.factory.flow.levels as levels
import app.factory.flow.qa_receipts as qa_receipts
from app.factory.flow.qa_brief import Cover, GradingItem, QaReply
from pydantic import ValidationError

LEVEL = levels.level_ids()[0]
ITEMS = [
    GradingItem(id="g1", covers=[Cover(unassigned=0)], criterion="first is listed", evidence="read app.py"),
    GradingItem(id="g2", covers=[Cover(unassigned=1)], criterion="a total is shown", evidence="read ui.py"),
]
FILES = {"app.py": "def orders():\n    return list_all()\n", "ui.py": "show(total)\n"}


@dataclass
class Build:
    build_id: str = "b1"
    round: int = 1
    status: str = "BUILT"
    start: Optional[object] = object()


def _v(item_id, verdict="met", evidence="return list_all()", why=""):
    return {"item_id": item_id, "verdict": verdict, "evidence": evidence, "why": why}


def _reply(*verdicts, **extra):
    return {"verdicts": list(verdicts), **extra}


class Scripted:
    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


def _grade(tmp_path, llm, items=ITEMS, build=None, returns=1, round_=1, fingerprint="fp1"):
    return grader.run_grading(
        build or Build(), round_, tmp_path / "qa", items, FILES,
        fingerprint=fingerprint, level_id=LEVEL, llm=llm, reply_returns=returns,
    )


@pytest.mark.parametrize(
    ("build_id", "fingerprint"), [("b1", "fp1"), ("b9", "fp9")]
)
def test_run_grading_passes_only_when_every_item_is_met_with_real_evidence(
    tmp_path, build_id, fingerprint
):
    llm = Scripted(_reply(_v("g1"), _v("g2", evidence="show(total)")))
    receipt = _grade(tmp_path, llm, build=Build(build_id=build_id), fingerprint=fingerprint)
    disk = qa_receipts.GraderReceipt.model_validate(
        json.loads((tmp_path / "qa" / "GRADER_RECEIPT.json").read_text(encoding="utf-8"))
    )
    assert receipt.status == disk.status == "PASS"
    assert (disk.build_id, disk.fingerprint, disk.level) == (build_id, fingerprint, LEVEL)


@pytest.mark.parametrize(
    "reply, status",
    [
        (_reply(_v("g1"), _v("g2", "not_met", "", "no total")), "FAIL"),
        (_reply(_v("g1"), _v("g2", evidence="show(total)"), level_breaches=["a role screen"]), "FAIL"),
        (_reply(_v("g1"), _v("g2", evidence="show(total)"), advisory=[{"item_id": "", "note": "slow"}]), "PASS"),
    ],
)
def test_run_grading_a_breach_fails_even_when_unlisted_and_advisory_does_not(tmp_path, reply, status):
    receipt = _grade(tmp_path, Scripted(reply))
    assert receipt.status == status


@pytest.mark.parametrize("status", ["NOT_BUILT", "FAILED"])
def test_run_grading_refuses_before_step_7_ended_and_writes_nothing(tmp_path, status):
    llm = Scripted(_reply(_v("g1"), _v("g2")))
    with pytest.raises(Exception, match=status):
        _grade(tmp_path, llm, build=Build(status=status))
    assert llm.seen == [] and not (tmp_path / "qa").exists()


@pytest.mark.parametrize(
    "bad",
    [
        "prose",
        _reply(_v("g1")),
        _reply(_v("g1"), _v("g2"), _v("g2")),
        _reply(_v("g1"), _v("g2"), _v("zz")),
        _reply(_v("g1"), _v("g2", "maybe")),
        _reply(_v("g1"), _v("g2", evidence="text no file holds")),
        _reply(_v("g1"), _v("g2", evidence="show(total)"), advisory="x"),
    ],
)
def test_check_reply_returns_a_reply_that_fails_a_check_then_refuses(tmp_path, bad):
    ids = ["g1", "g2"]
    assert grader._check_reply(bad, ids, FILES)
    llm = Scripted(bad, bad)
    with pytest.raises(grader.GraderRefused):
        _grade(tmp_path, llm, returns=1)
    assert len(llm.seen) == 2 and "returned" in llm.seen[1][-1]["content"]
    assert not (tmp_path / "qa").exists(), "a refused reply is never a receipt"


@pytest.mark.parametrize(
    "quote", ["def orders():  return   list_all()", "def  orders():" + chr(10) * 2 + "    return list_all()"]
)
def test_check_reply_accepts_whitespace_differences_in_a_quote_and_a_good_reply_after_a_return(
    tmp_path, quote
):
    good = _reply(_v("g1", evidence=quote), _v("g2", evidence="show(total)"))
    assert grader._check_reply(good, ["g1", "g2"], FILES) == ""
    receipt = _grade(tmp_path, Scripted("prose", good), returns=1)
    assert receipt.status == "PASS"


@pytest.mark.parametrize("build_id", ["b1", "b2"])
def test_run_grading_refuses_an_empty_grading_list(tmp_path, build_id):
    with pytest.raises(grader.GradingListMalformed):
        _grade(tmp_path, Scripted(), items=[], build=Build(build_id=build_id))
    assert not (tmp_path / "qa").exists()


@pytest.mark.parametrize(
    "grading",
    [
        [{"id": "g1", "covers": [{"unassigned": 0}], "criterion": "c"}],
        [{"id": "", "covers": [{"unassigned": 0}], "criterion": "c", "evidence": "e"}],
        [{"id": "g1", "covers": [{"unassigned": 0}], "text": "c", "evidence": "e"}],
        [
            {"id": "a", "covers": [{"unassigned": 0}], "criterion": "c", "evidence": "e"},
            {"id": "a", "covers": [{"unassigned": 1}], "criterion": "d", "evidence": "f"},
        ],
    ],
)
def test_run_grading_never_sees_a_grading_list_step_6_refuses(grading):
    """The id and duplicate checks step 8 dropped are step 6's: the grading-only
    QaReply refuses these (a missing evidence, an empty id, a wrong key, a
    duplicate id)."""
    with pytest.raises(ValidationError):
        QaReply.model_validate({"grading": grading})


@pytest.mark.parametrize("index", [0, 1])
def test_grading_messages_carry_criterion_and_evidence_the_level_and_the_files(index):
    text = "\n".join(m["content"] for m in grader.grading_messages(LEVEL, ITEMS, FILES))
    item = ITEMS[index]
    assert f"- {item.id}: {item.criterion} (check: {item.evidence})" in text
    assert "=== ui.py ===" in text and "text" not in item.model_dump()
    assert levels.specs_text(LEVEL) in text
    assert all(entry in text for entry in levels.not_at_this_level(LEVEL))


@pytest.mark.parametrize(
    ("first", "second", "total"), [("alpha", "beta", 9), ("one", "twelve", 9)]
)
def test_collect_evidence_reads_text_files_skips_binary_and_names_what_has_no_room(
    tmp_path, first, second, total
):
    assert len(first) + len(second) == total
    (tmp_path / "a.txt").write_text(first, encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text(second, encoding="utf-8")
    (tmp_path / "bin.dat").write_bytes(b"\xff\xfe\x00\x80")
    (tmp_path / "skipme").mkdir()
    (tmp_path / "skipme" / "c.txt").write_text("gamma", encoding="utf-8")
    got = grader.collect_evidence(tmp_path, max_bytes=100, skip_dirs=["skipme"])
    assert got == {"a.txt": first, "sub/b.txt": second}
    small, large = sorted([("a.txt", first), ("sub/b.txt", second)], key=lambda f: len(f[1]))
    short = grader.collect_evidence(tmp_path, max_bytes=8, skip_dirs=["skipme"])
    assert short.pop(grader.NOT_SHOWN_ENTRY).endswith(f"was not read.\n{large[0]} ({len(large[1])} bytes)")
    assert short == dict([small])
    assert grader.collect_evidence(tmp_path, max_bytes=9, skip_dirs=["skipme"]) == got


# ---- seat calibration points 18 and 19 (seat run of 12 Dec) ------------------------


@pytest.mark.parametrize(
    "bad,faults",
    [
        # the seat's wrong move: g2 missing, an invented g6, a paraphrase on g1
        (_reply(_v("g1", evidence="it lists every order"), _v("g6")),
         ["1) every Grading List item needs exactly one verdict; missing ['g2'], unknown ['g6']",
          "2) the evidence for g1 is not an excerpt"]),
        (_reply(_v("g1", "maybe"), _v("g2", evidence="no file holds this"), advisory="x"),
         ["1) the verdict for g1 must be", "2) the evidence for g2 is not an excerpt",
          "3) advisory must be a list of objects"]),
    ],
)
def test_check_reply_names_every_fault_in_one_return(tmp_path, bad, faults):
    """Point 18: every fault is in the one return, numbered; the corrected reply is taken."""
    problem = grader._check_reply(bad, ["g1", "g2"], FILES)
    position = [problem.index(f) for f in faults]
    assert position == sorted(position) and f"{len(faults) + 1})" not in problem
    good = _reply(_v("g1"), _v("g2", evidence="show(total)"))
    llm = Scripted(bad, good)
    assert _grade(tmp_path, llm, returns=1).status == "PASS"
    assert llm.seen[1][-1]["content"].startswith("Your reply was returned: 1) ")
    assert grader._check_reply("prose", ["g1"], FILES) == "the reply is not one JSON object"


@pytest.mark.parametrize("index", [0, 1])
def test_grading_messages_teach_how_to_quote_for_an_absence(index):
    """Point 19: an absence is quoted from the file that would hold it, with what was searched in why."""
    system = grader.grading_messages(LEVEL, ITEMS[index:], FILES)[0]["content"]
    assert "For a criterion about an absence" in system
    assert "quote the file that would hold it if it were there" in system and 'say in "why" what you searched' in system
    assert ITEMS[index].criterion not in system


def _collected(pulled=None, packs=None):
    """The Collector's own list of what it copied (docs/BLOCKS_COLLECTED.json)."""
    return {"pulled": pulled or {}, "packs": packs or {}, "from_scratch": [], "manifest": []}


@pytest.mark.parametrize("workspace_dir", sorted(grader.WORKSPACE_DIRS))
@pytest.mark.parametrize("product_file", ["app/main.py", "svc/run.py"])
def test_the_coders_own_folders_are_not_evidence_and_do_not_count_to_the_limit(tmp_path, workspace_dir, product_file):
    """Whole-run seat test, 19 Dec 2026: the coder CLI's home sits in the product
    root (14 MB of its own session text) and the evidence passed the limit, so
    no product was graded. Those folders are not the product; a block copied
    from the Store is named, and its card shown."""
    for rel, text in [(product_file, "V = 1\n"), ("vendor/blocks/b/block.py", "B = 2\n"),
                      ("docs/BLOCKS_COLLECTED.json", json.dumps(_collected(pulled={"b": {"path": "vendor/blocks/b"}}))),
                      (f"{workspace_dir}/sessions/big.json", "x" * 5000), (f"pkg/{workspace_dir}/deep.txt", "y" * 5000)]:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    got = grader.collect_evidence(tmp_path, max_bytes=400)
    assert set(got) == {product_file, grader.COPIES_ENTRY} and got[product_file] == "V = 1\n"
    assert got[grader.COPIES_ENTRY].endswith("\nvendor/blocks/b/block.py")
    assert grader.NOT_SHOWN_ENTRY in grader.collect_evidence(tmp_path, max_bytes=400, skip_dirs=())


@pytest.mark.parametrize("paper", ["docs/WORK_PLAN.md", "docs/WORK_PLAN.json", "docs/PLAN_REVIEW.json", "docs/flow_stops/1.json"])
def test_the_factorys_own_papers_are_no_evidence_and_the_products_own_guide_is(tmp_path, paper):
    """The owner's maintenance pilot of 25 December was finished and not graded: the product was
    under the limit and the plan, the brief and the reviews took it over."""
    for rel, text in [("app/main.py", "V = 1\n"), ("docs/GUIDE.md", "how to use it"), (paper, "a reset link is mailed " * 100)]:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    got = grader.collect_evidence(tmp_path, max_bytes=100)
    assert set(got) == {"app/main.py", "docs/GUIDE.md"}
    # What only a plan says proves nothing about the product.
    said = {"verdicts": [{"item_id": "g1", "verdict": "met", "evidence": "a reset link is mailed", "why": "w"}], "level_breaches": [], "advisory": []}
    assert "is not an excerpt" in grader._check_reply(said, ["g1"], got)


@pytest.mark.parametrize("worker_list, kept_as_product", [("_NOT_AUTHORED_DIRS", {"vendor"}), ("_TOOL_DIRS", set())])
def test_the_evidence_skip_list_is_the_writer_workers_own_lists(worker_list, kept_as_product):
    from app.factory.flow import codewhale_worker as worker

    own = getattr(worker, worker_list)
    # Every name of the worker's list is skipped, except what is product
    # (a pulled block or pack under vendor/ is evidence).
    assert own - kept_as_product <= grader.WORKSPACE_DIRS
    assert not (kept_as_product & grader.WORKSPACE_DIRS)
    # And nothing else is: the set is exactly the worker's two lists less
    # vendor, plus the CLI's state folder beside its home.
    assert grader.WORKSPACE_DIRS == (worker._NOT_AUTHORED_DIRS - {"vendor"}) | worker._TOOL_DIRS | {".codewhale"}
    assert "docs" not in grader.WORKSPACE_DIRS


@pytest.mark.parametrize("folder,card,body", [("vendor/blocks/reader", "block.json", "kread/core.py"), ("vendor/packs/teaching", "manifest.json", "teaching.json")])
def test_the_grader_reads_the_products_own_code_and_the_cards_of_what_was_copied(tmp_path, folder, card, body):
    """The owner's Handy build of 24 December was finished and not graded: the blocks copied
    from the Store alone passed the limit. The Store gate compares them; the Grader need not."""
    def put(path, text):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")

    put("app/main.py", "own code")
    put("vendor/own_notes.txt", "no copy: it stands in no block's folder")
    beside = f"{folder}_of_the_writer/hidden.py"
    put(beside, "the Writer's own, in a folder the Collector did not make")
    kind, name = ("pulled" if "blocks" in folder else "packs"), folder.rsplit("/", 1)[1]
    put("docs/BLOCKS_COLLECTED.json", json.dumps(_collected(**{kind: {name: {"path": folder}}})))
    put(f"{folder}/{card}", "what the copy is")
    put(f"{folder}/{body}", "x" * 5000)
    got = grader.collect_evidence(tmp_path, max_bytes=900)
    assert got[beside].startswith("the Writer's own") and beside not in got[grader.COPIES_ENTRY]
    assert got["app/main.py"] == "own code" and got[f"{folder}/{card}"] == "what the copy is"
    assert "vendor/own_notes.txt" in got and f"{folder}/{body}" not in got
    assert f"{folder}/{body}" in got[grader.COPIES_ENTRY] and "copied as they are" in got[grader.COPIES_ENTRY]
    # Naming a copied file proves nothing about the product.
    for quote, reason in ((f"{folder}/{body}", "is not an excerpt"), ("own code", "")):
        reply = {"verdicts": [{"item_id": "g1", "verdict": "met", "evidence": quote, "why": "w"}], "level_breaches": [], "advisory": []}
        assert (reason in grader._check_reply(reply, ["g1"], got)) if reason else grader._check_reply(reply, ["g1"], got) == ""
    # Naming a file that found no room proves nothing either, and it takes no room from the rest.
    put("app/large.py", "y" * 901)
    full = grader.collect_evidence(tmp_path, max_bytes=900)
    assert full.pop(grader.NOT_SHOWN_ENTRY).endswith("\napp/large.py (901 bytes)") and full == got


@pytest.mark.parametrize("tool", [".testvenv/pyvenv.cfg", ".anything/six-1.17.0.dist-info/METADATA"])
def test_the_planned_files_are_read_first_whatever_the_coder_left_beside_them(tmp_path, tool):
    """Earlier whole runs left 20 MB of installed packages in the product under names no list had."""
    from tests.factory.flow.build_root import make_root

    make_root(tmp_path, ["app/main.py", "app/big.py"])
    folder = tool.split("/", 1)[0]
    texts = {"app/main.py": "V = 1\n", "app/big.py": "b" * 300, "notes.txt": "n" * 40, "vendor/own.py": "o" * 60,
             tool: "x", f"{folder}/lib/pkg.py": "x" * 9}
    for rel, text in texts.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    for room, seen in ((306, {"app/main.py", "app/big.py"}), (346, {"app/main.py", "app/big.py", "notes.txt"})):
        got = grader.collect_evidence(tmp_path, max_bytes=room)
        told = got.pop(grader.NOT_SHOWN_ENTRY)
        assert set(got) == seen and "vendor/own.py (60 bytes)" in told and folder not in told


@pytest.mark.parametrize("index", [0, 1])
def test_grading_messages_teach_what_holds_a_build_and_what_is_a_note(index):
    """The Grader had no word on when a small thing is a note, and held a finished build for a
    button whose step the server refused."""
    said = " ".join(grader.grading_messages(LEVEL, [ITEMS[index]], FILES)[0]["content"].split())
    for taught in ("holds the whole build", "a rule that the server keeps is kept", "you can name no such harm, the item is \"met\"",
                   "A note in advisory is one of two things and nothing else", "is \"not_met\" in the round you first see it"):
        assert taught in said


@pytest.mark.parametrize(
    "note, fault",
    [
        ({"item_id": "g2", "note": "the total leaves out what was returned"}, "is on g2 and does not say in still_right"),
        ({"item_id": "g1", "note": "the oldest row is cut off", "still_right": "  "}, "is on g1 and does not say in still_right"),
        ({"item_id": "g7", "note": "an unused helper"}, "names 'g7', which is no item"),
        ({"item_id": "", "note": " "}, "has no note"),
        ("an unused helper", "must be a list of objects"),
    ],
)
def test_a_note_on_a_listed_item_says_what_is_right_all_the_same_or_the_item_fails(tmp_path, note, fault):
    """In five whole runs 46 of 63 notes were on items of the list that had been judged met."""
    met = [_v("g1"), _v("g2", evidence="show(total)")]
    assert fault in grader._check_reply(_reply(*met, advisory=[note]), ["g1", "g2"], FILES)
    failed = _reply(_v("g1"), _v("g2", "not_met", "", "what was returned is left out"))
    assert _grade(tmp_path, Scripted(_reply(*met, advisory=[note]), failed)).status == "FAIL"


@pytest.mark.parametrize("item, right", [("g2", "the figure is right"), ("", None)])
def test_a_note_that_breaks_nothing_is_kept_with_the_item_it_is_on(tmp_path, item, right):
    note = {"item_id": item, "note": "the label is in another currency", **({"still_right": right} if right else {})}
    receipt = _grade(tmp_path, Scripted(_reply(_v("g1"), _v("g2", evidence="show(total)"), advisory=[note])))
    assert (receipt.status, receipt.advisory, receipt.advisory_items) == ("PASS", [note["note"]], [item])


@pytest.mark.parametrize("verdict, why, breaches", [("not_met", "no total\n  on the page", ["a role screen"]), ("met", "", [])])
def test_the_grader_is_shown_what_he_said_in_the_round_before(tmp_path, verdict, why, breaches):
    first = _grade(tmp_path, Scripted(_reply(
        _v("g1"), _v("g2", verdict, "show(total)", why), level_breaches=breaches, advisory=[{"item_id": "", "note": "a slow list"}])))
    llm = Scripted(_reply(_v("g1"), _v("g2", evidence="show(total)")))
    grader.run_grading(Build(round=2), 2, tmp_path / "qa", ITEMS, FILES, fingerprint="fp1", level_id=LEVEL, llm=llm, reply_returns=0, last=first)
    told = llm.seen[0][1]["content"]
    assert "in the round before" in told and f"- g2: {verdict}. {' '.join(why.split())}" in told and "- note: a slow list" in told
    assert all(f"- the level does not allow: {breach}" in told for breach in breaches)
    assert "in the round before" not in grader.grading_messages(LEVEL, ITEMS, FILES)[1]["content"]
