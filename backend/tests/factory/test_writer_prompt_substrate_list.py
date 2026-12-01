"""The writer is told which files the Factory backfills from the data that
defines them (data_lifecycle.platform_substrate), not from a hand-kept list.

A backfilled file once reached the prompt only through a floor line's text;
when that line left the floor, the prompt stopped naming the file while the
Factory still wrote it. These tests change the substrate and read the prompt.
"""

from __future__ import annotations

import pytest

from app.factory.build import data_lifecycle
from app.factory.build.writer_prompt import render_writer_prompt


class _Bp:
    product_id = "p1"
    product_name = "P1"
    vertical = "v1"
    summary = "s1"


def _substrate_block(prompt: str) -> list[str]:
    """The bullet lines between the backfill sentence and the next prose line."""
    head = "wherever you have not:\n"
    start = prompt.index(head) + len(head)
    lines: list[str] = []
    for line in prompt[start:].splitlines():
        if not line.startswith("- "):
            break
        lines.append(line[2:])
    return lines


def _with_substrate(monkeypatch, entries):
    monkeypatch.setattr(data_lifecycle, "platform_substrate", lambda: list(entries))
    return _substrate_block(render_writer_prompt(_Bp(), brief="x"))


def test_the_listed_files_are_exactly_the_real_substrate_in_order():
    listed = _substrate_block(render_writer_prompt(_Bp(), brief="x"))
    assert listed == [rel for rel, _ in data_lifecycle.platform_substrate()]
    assert listed  # never vacuous


@pytest.mark.parametrize(
    "entries",
    [
        [("app/a_one.py", ""), ("scripts/b_two.sh", "")],
        [("docs/c_three.json", ""), ("app/d_four.py", ""), ("e_five.ini", "")],
    ],
)
def test_the_list_follows_the_substrate_it_is_given(monkeypatch, entries):
    assert _with_substrate(monkeypatch, entries) == [rel for rel, _ in entries]


def test_a_file_added_to_the_substrate_is_named_and_a_removed_one_is_not(monkeypatch):
    real = list(data_lifecycle.platform_substrate())
    added = real + [("scripts/added_by_test.sh", "")]
    assert "scripts/added_by_test.sh" in _with_substrate(monkeypatch, added)

    dropped_rel = real[-1][0]
    listed = _with_substrate(monkeypatch, real[:-1])
    assert dropped_rel not in listed
    assert listed == [rel for rel, _ in real[:-1]]


def test_an_empty_substrate_lists_nothing_and_keeps_the_prose(monkeypatch):
    assert _with_substrate(monkeypatch, []) == []
    prompt = render_writer_prompt(_Bp(), brief="x")
    assert "Do not\ncreate an app/migrations/ package" in prompt
