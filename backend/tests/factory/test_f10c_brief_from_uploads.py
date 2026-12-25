"""F-10c-a: uploaded documents are folded into the draft brief, cited as
document:<filename>, so what gets drafted (and built) reflects them. A draft
with NO uploaded documents is byte-identical to before. Full-dotted import so
the mutation gate selects this module.
"""
from __future__ import annotations

import pytest

import app.factory.platform_chat_flow as pcf  # noqa: F401  dotted token for CI-M
from app.factory.platform_chat_flow import draft_from_chat, uploaded_docs_digest
from app.models.session import SessionState


def _state(chunks, names):
    s = SessionState(session_id="sess_f10c", user_id="u1")
    s.chunks = chunks
    s.source_files = names
    return s


@pytest.mark.parametrize(
    "chunks, names, has_doc",
    [
        ([], [], False),
        (
            ["Time for Completion is 730 days.", "LD rate is 0.1% per day."],
            ["contract.pdf", "contract.pdf"],
            True,
        ),
    ],
)
def test_uploaded_docs_digest_labels_by_filename_or_is_empty(chunks, names, has_doc):
    digest = uploaded_docs_digest(_state(chunks, names))
    if has_doc:
        assert "document:contract.pdf" in digest
        assert "Time for Completion is 730 days." in digest
    else:
        assert digest == ""  # no upload -> no digest (draft stays byte-identical)


@pytest.mark.parametrize(
    "chunks, names, augmented",
    [
        ([], [], False),
        (["Accepted Contract Amount is SAR 39,098,392.98."], ["boq.xlsx"], True),
    ],
)
def test_draft_from_chat_folds_uploads_and_is_byte_identical_without_them(
    monkeypatch, chunks, names, augmented
):
    # The drafter still sees the upload digest. The brief the runner stores
    # is customer_brief.v1: the customer's words as ask, documents from the
    # session's file names.
    from app.factory.build.customer_brief import read_brief

    seen: dict = {}
    real = pcf.draft_blueprint_from_brief

    def _spy(text, **kwargs):
        seen["text"] = text
        return real(text, **kwargs)

    monkeypatch.setattr(pcf, "draft_blueprint_from_brief", _spy)
    msg = "Build a contracts administration platform for a civil works project"
    s = _state(chunks, names)
    draft_from_chat(s, msg)
    record, problems = read_brief(s.product_design.brief)
    assert problems == []
    assert record is not None and record.ask == msg
    assert seen["text"].startswith(msg)
    if augmented:
        assert "document:boq.xlsx" in seen["text"]
        assert "Accepted Contract Amount is SAR 39,098,392.98." in seen["text"]
        assert record.uploads is True
        assert record.file_types == ("xlsx",)
    else:
        assert seen["text"] == msg
        assert record.uploads is False
        assert record.file_types == ()


@pytest.mark.parametrize(
    "chunks, names, exp_chunks, exp_folded",
    [
        ([], [], 0, False),
        (["Time for Completion is 730 days.", "LD rate is 0.1%."],
         ["contract.pdf", "contract.pdf"], 2, True),
    ],
)
def test_draft_result_carries_brief_diag(chunks, names, exp_chunks, exp_folded):
    # ORDERS_1735Z trace: the draft result reports the state the drafter saw —
    # source_files it carried and whether the digest folded — so a live cited=[]
    # is diagnosable from the artifact, not guessed.
    s = _state(chunks, names)
    s.loaded_from = "memory"  # discriminator (ORDERS_1810Z): must pass through
    res = draft_from_chat(s, "Build a contracts platform")
    diag = res["_brief_diag"]
    assert diag["chunks"] == exp_chunks
    assert diag["source_files"] == names[:8]
    assert diag["source_files_count"] == len(names)
    assert diag["digest_folded"] is exp_folded
    assert diag["loaded_from"] == "memory"  # kills drop/const on the discriminator
    assert ":" in diag["worker"]  # host:pid of the drafting process


@pytest.mark.parametrize(
    "chunks, names, exp_digest, exp_files",
    [
        (["Time for Completion is 730 days."], ["contract.pdf"], True, ["contract.pdf"]),
        ([], [], False, []),
    ],
)
def test_draft_persists_brief_diag_on_product_design(chunks, names, exp_digest, exp_files):
    # F-10c-a / F4 Step 1: the pilot reads the diagnostic off the product
    # endpoint, so draft_from_chat must park it on product_design, not only
    # stream it back in the chat response.
    s = _state(chunks, names)
    s.loaded_from = "memory"
    res = draft_from_chat(s, "Build a contracts platform")
    assert s.product_design.brief_diag is not None
    assert s.product_design.brief_diag == res["_brief_diag"]
    assert s.product_design.brief_diag["digest_folded"] is exp_digest
    assert s.product_design.brief_diag["source_files"] == exp_files


@pytest.mark.parametrize("sizes, given", [
    ({"rates.md": 900, "contract.pdf": 1_293_905}, {"rates.md": 900, "contract.pdf": 59_100}),
    ({"a.pdf": 50_000, "b.xlsx": 90_000, "c.docx": 10_000}, {"c.docx": 10_000, "a.pdf": 25_000, "b.xlsx": 25_000}),
    ({"small.md": 40, "note.docx": 60}, {"small.md": 40, "note.docx": 60}),
])
def test_a_big_document_leaves_room_for_the_others_and_says_it_was_not_read_whole(sizes, given):
    signs = dict(zip(sizes, "xyz"))
    digest = uploaded_docs_digest(_state([signs[name] * size for name, size in sizes.items()], list(sizes)))
    for name, size in sizes.items():
        assert digest.count(signs[name] * 40) and max(map(len, __import__("re").findall(signs[name] + "+", digest))) == given[name]
        said = f"Only the first {given[name]:,} of the {size:,} characters of {name} are here"
        assert (said in digest) is (given[name] < size)
