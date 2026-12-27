"""A document the user uploads reaches the build as they wrote it: nothing twice,
nothing cut in the middle of a word, no blank line or indent lost."""

from __future__ import annotations

import pytest

from app.core import chroma_store, upload_processor
from app.core.session_store import create_session, get_session
from app.factory.platform_chat_flow import uploaded_docs_digest

# two trades, each long enough to be cut into several chunks
BREAD = "# Dough\n\n" + "\n".join(f"- Loaf {n}: flour {n * 40} g, water {n * 27} g, salt {n} g" for n in range(1, 61))
BOOKS = "# Fines\n\n```\nfine = days x rate\n    never above the cap\n```\n\n" + "\n\n".join(
    f"Shelf {n} is lent for {n + 6} days and its rate is {n / 100:.2f} a day." for n in range(1, 61)
)


async def _uploaded(monkeypatch, tmp_path, **files):
    async def vectors(chunks):
        return [[1.0, float(n)] for n, _ in enumerate(chunks)], {"model": "of this test", "dimensions": 2}

    monkeypatch.setattr(chroma_store, "CHROMA_PERSIST_DIR", str(tmp_path / "chroma"))
    monkeypatch.setattr(chroma_store, "_chroma_client", None)
    monkeypatch.setattr(upload_processor, "embed_chunks", vectors)
    session = create_session(f"sess_{tmp_path.name}", "a_customer").session_id
    for name, text in files.items():
        path = tmp_path / f"{name}.md"
        path.write_text(text, encoding="utf-8")
        await upload_processor.process_upload(session, [str(path)], [f"{name}.md"])
    return get_session(session)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [BREAD, BOOKS], ids=["bread", "books"])
async def test_the_build_is_given_the_document_as_it_was_written(monkeypatch, tmp_path, text):
    state = await _uploaded(monkeypatch, tmp_path, rules=text)
    assert len(state.chunks) > 2, "the document has to be cut for this test to mean anything"
    assert uploaded_docs_digest(state).endswith("document:rules.md:\n" + text)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [BREAD, BOOKS], ids=["bread", "books"])
async def test_a_document_uploaded_before_its_text_was_kept_is_said_once(monkeypatch, tmp_path, text):
    state = await _uploaded(monkeypatch, tmp_path, rules=text)
    state.documents = {}
    body = uploaded_docs_digest(state).split("document:rules.md:\n")[1]
    assert body.split("\n") == [line.strip() for line in text.split("\n") if line.strip()]


@pytest.mark.asyncio
@pytest.mark.parametrize("first, second", [(BREAD, BOOKS), (BOOKS, BREAD)], ids=["bread", "books"])
async def test_a_second_document_joins_the_first_and_a_new_copy_takes_its_place(monkeypatch, tmp_path, first, second):
    state = await _uploaded(monkeypatch, tmp_path, one=first, two=second)
    assert state.documents == {"one.md": first, "two.md": second}
    path = tmp_path / "again.md"
    path.write_text("Only this now.", encoding="utf-8")
    await upload_processor.process_upload(state.session_id, [str(path)], ["one.md"])
    now = get_session(state.session_id)
    assert now.documents == {"one.md": "Only this now.", "two.md": second}
    assert set(now.source_files) == {"one.md", "two.md"} and now.source_files.count("one.md") == 1  # no piece of the old copy
    assert len(now.embeddings) == len(now.chunks) == len(now.source_files) > 2  # each piece can be found


@pytest.mark.parametrize("chunks, whole", [
    (["short", "next"], "short\nnext"),
    (["a" * 150, "a" * 100 + "\nb"], "a" * 150 + "\nb"),
    ([], ""),
])
def test_only_what_a_chunk_says_again_is_left_out(chunks, whole):
    assert upload_processor.text_of_chunks(chunks) == whole
