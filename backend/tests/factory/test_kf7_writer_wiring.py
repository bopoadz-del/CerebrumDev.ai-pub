"""K-F7 PR B: the writer run wires the formula findings check (roles_handlers).

Kills N1, N2, N7, N8, N12 and X9. Synthetic tmp_path trees only.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.factory.build.roles_handlers as roles_handlers  # noqa: F401  (CI-M maps this file)


def _fr():
    import app.factory.build.formula_resolution as formula_resolution

    return formula_resolution


IMPROVISED_LABEL = "improvised, no Store coverage"


class _BP:
    def __init__(self, vertical):
        self.product_id = "p_x"
        self.product_name = "X"
        self.vertical = vertical
        self.summary = "s"
        self.capabilities = []


def _write_defs(root: Path, lines):
    fr = _fr()
    path = root / fr.WRITER_DEFINITIONS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    cands = root / fr.WRITER_CANDIDATES_REL
    cands.write_text(json.dumps({"definition": "imp_g"}) + "\n", encoding="utf-8")


GOOD_ROW = json.dumps({"id": "imp_g", "label": IMPROVISED_LABEL, "source": "Ref"})


class _Stop(Exception):
    pass


# --- R1 (orchestrator add): the production writer path runs the check -------


@pytest.mark.parametrize("store, expect", [
    ([{"id": "imp_g"}], ["imp_g: the Store covers this; use the Store definition"]),
    ([{"id": "other"}], []),
])
def test_n7_the_flag_grades_against_the_store_it_was_given(tmp_path, store, expect):
    from app.factory.build import roles_handlers as rh

    _write_defs(tmp_path, [GOOD_ROW])
    notes = []

    class Ctx:
        def note(self, msg, **kw):
            notes.append(msg)

    got = rh._flag_writer_formulas(Ctx(), tmp_path, {"kernel_index": [], "store_index": store})
    assert got == expect
    assert notes == [f"writer formula: {e}" for e in expect]


# --- B12 (G2 #100 29de1fb): callers pass list indexes; a None or missing
# index is a caller bug and must raise, never be audited against nothing.

@pytest.mark.parametrize("sources", [
    {"kernel_index": None, "store_index": []},
    {"kernel_index": [], "store_index": None},
    {"store_index": []},
    {"kernel_index": []},
])
def test_b12_a_none_or_missing_index_raises(tmp_path, sources):
    from app.factory.build import roles_handlers as rh

    _write_defs(tmp_path, [GOOD_ROW])

    class Ctx:
        def note(self, msg, **kw):
            pass

    try:
        rh._flag_writer_formulas(Ctx(), tmp_path, sources)
        raised = None
    except (TypeError, KeyError) as exc:
        raised = type(exc).__name__
    assert raised is not None, f"a None/missing index was silently accepted: {sources}"
