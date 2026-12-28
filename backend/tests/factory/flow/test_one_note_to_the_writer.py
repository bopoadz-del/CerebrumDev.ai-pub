"""The one note the Writer gets while he builds: it reaches him, he shows that he read it,
and it goes nowhere with the product.

Two unlike products throughout: a bakery's orders and a reading room's loans.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json

import pytest

from app.factory.flow import build_round as br
from app.factory.flow import close_declaration, flow_run, own_files, second_look, writer_note
from app.factory.flow.qa_round import NOTE_LEAD, free_notes
from tests.factory.flow.build_root import whole_sheet
from tests.factory.flow.test_build_round_chain import (
    AFTER_RETRY, BUILD, CRITERION, FIRST, GREEN, ORDER_ONLY, START, Passes, _outcome, _product, _round,
)

PRODUCTS = [pytest.param(["bakery/orders.py"], "the order page has no total", id="bakery"),
            pytest.param(["room/loans.py", "room/readers.py"], "a late loan is shown in no list", id="reading room")]


class Writer:
    """A Writer who builds, and reads the note when he is told to look (``reads``)."""

    def __init__(self, paths, reads=True, sheet=None, does=None, says=None):
        self.paths, self.reads, self.sheet, self.does, self.says = paths, reads, sheet, does, says
        self.prompts, self.saw = [], []

    def __call__(self, prompt, root):
        self.prompts.append(prompt)
        note = root / writer_note.NOTE_RELPATH
        self.saw.append(note.read_text(encoding="utf-8") if note.is_file() else None)
        for path in self.paths:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(f"{path}\n", encoding="utf-8")
        said = {"start": START, "environment": [], "test_command": GREEN,
                close_declaration.SHEET: whole_sheet(root) if self.sheet is None else self.sheet}
        if self.reads and note.is_file():
            said[close_declaration.NOTE] = hashlib.sha256(note.read_bytes()).hexdigest()
        said.update(self.says or {})
        (root / close_declaration.CLOSE_DECLARATION_RELPATH).write_text(json.dumps(said), encoding="utf-8")
        if self.does:
            self.does(root)
        from app.factory.flow.codewhale_worker import WorkerReceipt
        return WorkerReceipt(status="completed", termination_reason=None, provider="fake", model="fake", error=None)


def _told(product, qa, said, by="architect"):
    writer_note.deliver(product, qa, BUILD, by=by, heading="From the Architect", lines=[said])


def _retry(notes):
    return dataclasses.replace(_outcome("RETRY", 1, [ORDER_ONLY, *(NOTE_LEAD + n for n in notes)]), notes=notes)


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_a_note_that_is_there_is_told_of_in_the_first_message_and_the_hash_closes_the_build(tmp_path, paths, said):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    _told(product, qa, said)
    writer = Writer(paths)
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 1 and br.NOTE_NOT_READ not in receipt.sheet_open
    assert "docs/ARCHITECT_NOTE.md" in writer.prompts[0] and 'say that you read the note: "note"' in writer.prompts[0]
    assert "hand on to each" in writer.prompts[0]
    assert writer.saw == [f"# NOTE TO THE WRITER\n\n## From the Architect\n\n{said}\n"]
    # it stays for a Writer who is started again, with its copy in the build's record
    assert (product / writer_note.NOTE_RELPATH).read_text(encoding="utf-8") == writer.saw[0] == writer_note.given(qa, BUILD)


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_with_no_note_nothing_is_told_and_nothing_is_asked(tmp_path, paths, said):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    (product / writer_note.NOTE_RELPATH).write_text("of another build\n", encoding="utf-8")
    writer_note.deliver(tmp_path / "elsewhere", qa, "another-build", by="architect", heading="h", lines=[said])
    writer = Writer(paths)
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 1 and writer.saw == [None]
    assert "ARCHITECT_NOTE" not in writer.prompts[0] and receipt.sheet_open == [line for line in receipt.sheet_open if "note" not in line.lower()]


@pytest.mark.parametrize("paths, said", PRODUCTS)
@pytest.mark.parametrize("first", [{"reads": False}, {"says": {"note": "0" * 64}}, {"says": {"note": 7}}])
def test_a_pass_that_did_not_read_the_note_comes_back_once_and_keeps_both_its_passes(tmp_path, paths, said, first):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    _told(product, qa, said)
    red = {"says": {"test_command": [GREEN[0], "-c", "raise SystemExit(5)"]}}
    writer = Passes(Writer(paths, **first), Writer(paths, **red), Writer(paths))
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 3 and br.NOTE_NOT_READ not in receipt.sheet_open
    assert "read docs/ARCHITECT_NOTE.md" in writer.prompts[1] and "ended with exit 5" in writer.prompts[2]
    assert ("the note has changed since you read it" in writer.prompts[1]) == ("says" in first)


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_told_once_and_still_not_read_is_said_on_the_closed_build(tmp_path, paths, said):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    _told(product, qa, said)
    writer = Passes(Writer(paths, reads=False), Writer(paths, reads=False))
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 2 and br.NOTE_NOT_READ in receipt.sheet_open


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_the_graders_notes_go_into_the_same_file_and_the_earlier_hash_no_longer_counts(tmp_path, paths, said):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY, paths=paths)
    _told(product, qa, "a field is a date")
    before = hashlib.sha256((product / writer_note.NOTE_RELPATH).read_bytes()).hexdigest()
    writer = Passes(Writer(paths, says={"note": before}), Writer(paths))
    _record, receipt = _round(product, qa, writer, _retry([said]))
    note = (product / writer_note.NOTE_RELPATH).read_text(encoding="utf-8")
    assert receipt.status == "BUILT" and "the note has changed since you read it" in writer.prompts[1]
    assert note.index("## From the Architect\n\na field is a date") < note.index("## From the Grader, after round 1") < note.index(f"- {said}")
    assert NOTE_LEAD + said in writer.prompts[0]  # and in his message, as before


@pytest.mark.parametrize("clean, sealed", [("the order page has no total", CRITERION), ("a late loan is shown in no list", CRITERION.replace(" ", "\n", 1))])
def test_a_note_that_carries_sealed_text_reaches_neither_the_message_nor_the_file(tmp_path, clean, sealed):
    product, qa = _product(tmp_path, "prototype", AFTER_RETRY)
    grader = _outcome("RETRY", 1, []).grader.model_copy(update={"advisory": [clean, f"he wants {sealed}", " "]})
    notes = free_notes(grader, [CRITERION])
    writer = Writer(["svc/a.py"])
    _round(product, qa, writer, _retry(notes))
    for text in (writer.prompts[0], writer.saw[0]):
        assert clean in text and CRITERION not in " ".join(text.split())


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_what_the_note_said_is_held_by_the_writer(tmp_path, paths, said):
    """A list that is written after the note may say the same: that is no leak of the list."""
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    assert CRITERION in flow_run.withheld_texts(product, qa)
    _told(product, qa, f"{said}: {CRITERION}")
    assert CRITERION not in flow_run.withheld_texts(product, qa)


def _sheet_with_a_gap(product):
    first, *rest = whole_sheet(product)
    return [{"row": first["row"], "tests": []}, *rest]


@pytest.mark.parametrize("listed", [True, False])
@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_the_note_survives_a_second_look_that_fails(tmp_path, monkeypatch, paths, said, listed):
    """The real put_back runs. Off the list of our papers the note is taken away as the look's own."""
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    if not listed:
        monkeypatch.setattr(own_files, "FACTORY_RECORDS", own_files.FACTORY_RECORDS - {writer_note.NOTE_RELPATH.name.lower()})
    _told(product, qa, said)
    _told(product, qa, "from the Grader too", by="grader 1")
    put_back, seen = second_look.put_back, []

    def watched(root, qa_root):
        for copy in (qa / second_look.FOLDER / second_look.FILES).rglob(writer_note.NOTE_RELPATH.name):
            copy.unlink()  # a copy holds what stands on no list of ours; here it is as if the note came during the look
        put_back(root, qa_root)
        seen.append((root / writer_note.NOTE_RELPATH).is_file())

    monkeypatch.setattr(second_look, "put_back", watched)
    whole = writer_note.given(qa, BUILD)
    look = Writer(paths, says={"test_command": [GREEN[0], "-c", "raise SystemExit(5)"]})
    writer = Passes(Writer(paths, sheet=_sheet_with_a_gap(product)), look)
    _record, receipt = _round(product, qa, writer, None)
    assert receipt.status == "BUILT" and len(writer.prompts) == 2 and seen == [listed]
    if listed:
        assert (product / writer_note.NOTE_RELPATH).read_text(encoding="utf-8") == whole
        assert writer_note.unread(product, qa, BUILD) is None


@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_a_note_that_changes_during_a_second_look_does_not_pass_quietly(tmp_path, paths, said):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    _told(product, qa, said)
    first = Writer(paths, sheet=_sheet_with_a_gap(product))
    look = Writer(paths, does=lambda root: _told(root, qa, "one more thing", by="grader 1"))
    _record, receipt = _round(product, qa, Passes(first, look), None)
    # the look is not taken, and that the note in force was not read stands on the build
    assert receipt.status == "BUILT" and br.NOTE_NOT_READ in receipt.sheet_open


@pytest.mark.parametrize("harm", [lambda note: note.write_text("no corrections\n", encoding="utf-8"), lambda note: note.unlink()])
@pytest.mark.parametrize("paths, said", PRODUCTS)
def test_a_note_that_somebody_else_wrote_over_is_written_again_and_told(tmp_path, paths, said, harm):
    product, qa = _product(tmp_path, "prototype", FIRST, paths=paths)
    _told(product, qa, said)
    writer = Passes(Writer(paths, does=lambda root: harm(root / writer_note.NOTE_RELPATH)), Writer(paths))
    _record, receipt = _round(product, qa, writer, None)
    assert "stands there again as it was written" in writer.prompts[1] and receipt.status == "BUILT"
    assert said in writer.doubles[1].saw[0] and br.NOTE_NOT_READ not in receipt.sheet_open


@pytest.mark.parametrize("first, second", [("the order page has no total", "the total is on the order page"),
                                           ("a late loan is in no list", "a late loan is on the first page")])
def test_the_note_is_on_the_list_of_our_papers_and_the_same_part_is_said_once(tmp_path, first, second):
    assert own_files.is_factory_record(writer_note.NOTE_RELPATH) and writer_note.NOTE_RELPATH.as_posix() == "docs/ARCHITECT_NOTE.md"
    root, qa = tmp_path / "p", tmp_path / "q"
    _told(root, qa, first), _told(root, qa, "of the Grader", by="grader 1"), _told(root, qa, second)
    text = writer_note.given(qa, BUILD)
    assert first not in text and text.count(second) == text.count("of the Grader") == 1
    assert writer_note.has(qa, BUILD, "architect") and not writer_note.has(qa, "another", "architect")
    (qa / writer_note.RECORD).write_text("not a record", encoding="utf-8")
    assert writer_note.unread(root, qa, BUILD) is None and writer_note.given(qa, BUILD) == ""
