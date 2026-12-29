"""Step 1 proven as a chain: a fresh session, the level question, the level the
model names in chat (stored directly — no separate Save), the level's own
questions answered, the chat brief, and step 2's Architect accepting that brief.

The chat model is a test double that reads ONLY what the chat sends it: the
level list and the questions come from the kernel it is given, the turn
numbers from the numbered USER TURNS. The Architect is the recorded callable
of tests/factory/flow/test_architect_draft.py's kind. No model is called.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

import app.factory.flow.architect_draft as architect_draft
import app.factory.flow.chat as chat
import app.factory.flow.chat_session as cs
import app.factory.flow.levels as levels
from app.core import llm_config
from app.factory.flow.architect_order import ArchitectOrder
from app.factory.flow_adapter import flow_chat_turn
from app.factory.platform_chat_flow import uploaded_docs_digest

LEVELS = levels.level_ids()


class _Interviewer:
    """Reads the kernel and the numbered turns; asks, proposes and drafts."""

    def __init__(self):
        self.asked = []  # question ids, in the order asked
        self.cited = []  # (question id, turn index) of each answer

    def __call__(self, messages):
        system, user = messages[0]["content"], messages[1]["content"]
        said = user.rsplit("USER MESSAGE:\n", 1)[1]
        if "No build level is saved" in system:
            ids = re.findall(r"^- ([a-z_]+): ", system, flags=re.M)
            named = [lid for lid in ids if lid in said.split()]
            question = re.search(r'ask this and nothing else: "([^"]+)"', system).group(1)
            return {"action": "reply" if named else "ask_user", "message": question, "level": named[0] if named else ""}
        questions = re.findall(r"^- \[([a-z_]+)\] (.+)$", system, flags=re.M)
        turns = [int(n) for n in re.findall(r"^\[(\d+)\] ", user, flags=re.M)]
        if self.asked:
            self.cited.append((self.asked[-1], turns[-1]))
        if len(self.asked) < len(questions):
            qid, text = questions[len(self.asked)]
            self.asked.append(qid)
            return {"action": "ask_user", "message": text, "features_so_far": len(self.asked)}
        return {
            "action": "draft_platform",
            "message": "Drafting your brief.",
            "answered": [{"question_id": q, "turn_index": i} for q, i in self.cited],
            "features": [self.cited[0][1]],
            "out_of_scope": [],
        }


class _Architect:
    def __init__(self, reply):
        self.reply = reply
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.reply


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(
        llm_config, "get_llm_config", lambda: {"provider": "deepseek", "api_key": "k", "base_url": "https://x"}
    )


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_fresh_session_runs_to_a_brief_the_architect_accepts(configured, level_id):
    session = cs.ChatSession()
    model = _Interviewer()

    first = chat.chat_turn(session, "I run a yard and need software for it", model)
    assert (first.kind, first.message) == (chat.ReplyKind.ask, levels.level_question())
    assert session.level is None and session.questions_asked == 0

    questions = levels.questions_for(level_id)
    named = chat.chat_turn(session, f"the {level_id} level please", model)
    # the level named in chat is stored directly (owner ruling): no Save control,
    # and the same turn is decided at that level, so its first question comes back
    assert (named.kind, session.level, session.proposed_level) == (chat.ReplyKind.ask, level_id, None)
    assert chat.Control.confirm_level not in named.controls
    assert session.level == level_id

    answers = [f"answer {n} for {q['id']}, in my own words" for n, q in enumerate(questions)]
    reply = named
    for n, answer in enumerate(answers):
        assert (reply.kind, reply.message) == (chat.ReplyKind.ask, questions[n]["text"])
        reply = chat.chat_turn(session, answer, model)
    assert session.questions_asked == len(questions)
    assert session.features_so_far == (len(questions) if levels.asking_for(level_id) else None)

    assert reply.kind is chat.ReplyKind.brief
    brief = reply.chat_brief
    assert brief is session.chat_brief and brief["schema"] == "chat_brief.v1"
    assert brief["level"] == level_id
    assert [(a["question_id"], a["text"]) for a in brief["answers"]] == [
        (q["id"], a) for q, a in zip(questions, answers)
    ]
    assert brief["features"] == [{"turn_index": 2, "text": answers[0]}]
    lines = architect_draft.user_lines(brief)
    spoken = ["I run a yard and need software for it", f"the {level_id} level please", *answers]
    if levels.asking_for(level_id) is None:
        assert lines == spoken
    else:  # a rule is said back and agreed to: the turn takes with it what it answers, on to the Writer
        put = ["", levels.level_question(), *(q["text"] for q in questions)]
        assert lines == [f"{s}\n(said in answer to: {q})" if q else s for s, q in zip(spoken, put)]

    draft = {
        "level": level_id,
        "product_name": "Yard",
        "summary": "s",
        "capabilities": [
            {"id": f"cap_{q['id']}", "description": "d", "origin": "user", "requirement_refs": [n + 3], "blocks": []}
            for n, q in enumerate(questions[: levels.max_capabilities(level_id)])
        ],
    }
    architect = _Architect(draft)
    order = architect_draft.draft_order(brief, level_id, [], architect)
    assert isinstance(order, ArchitectOrder) and order.level == level_id
    assert [c.requirements for c in order.capabilities] == [[line] for line in lines[2:]]
    assert order.unassigned_requirements == lines[:2]
    assert f"3. {answers[0]}" in architect.seen[0][1]["content"]
    assert "1. I run a yard and need software for it" in architect.seen[0][1]["content"]


UPLOADS = [
    ({"manual.pdf": ["Torque every bolt to 40 Nm."]}, "document:manual.pdf:"),
    ({"prices.xlsx": ["Oak door 310"], "rules.docx": ["No work without", "a permit"]}, "document:rules.docx:"),
]


@pytest.mark.parametrize("files,label", UPLOADS)
@pytest.mark.parametrize("level_id", LEVELS)
def test_uploaded_documents_reach_the_chat_and_the_architect_at_the_level_that_reads_them(
    configured, level_id, files, label
):
    """The "+" stored the documents on the session and nothing handed them to
    the new engine: the chat and the Architect worked as if there were none.
    From the first message to the Architect's request, through the app's own
    session; at a level whose chat reads no uploads neither seat is shown them,
    and a session with no upload reads exactly as before."""
    model = _Interviewer()
    seen = []

    def chat_model(messages):
        seen.append(messages[1]["content"])
        return model(messages)

    def draft_with(state):
        model.__init__()
        seen.clear()
        session = cs.ChatSession()
        said = ["hello", level_id] + [f"answer {i}" for i in range(40)]
        for message in said:
            flow_chat_turn(state, session, message, chat_model)
            if session.chat_brief is not None:
                return session.chat_brief
        raise AssertionError("no brief was drafted")

    chunks = [text for body in files.values() for text in body]
    names = [name for name, body in files.items() for _ in body]
    product = SimpleNamespace(build_level=None, generation=None)
    state = SimpleNamespace(chat_history=[], product_design=product, chunks=chunks, source_files=names)
    brief = draft_with(state)
    request = architect_draft.draft_messages(brief, level_id, [])[1]["content"]
    digest = uploaded_docs_digest(state)
    read = levels.chat_uploads(level_id)
    assert label in digest and all(text in digest for text in chunks)
    assert (digest in seen[-1]) is read and digest not in request
    # the Architect has every line of it once, with its number
    assert all((f"| {line}\n" in request + "\n") is read for line in digest.strip().splitlines() if line)
    assert not any(text in user for user in (seen[-1], request) for text in chunks) or read

    none = SimpleNamespace(chat_history=[], product_design=product, chunks=[], source_files=[])
    plain = draft_with(none)
    assert "Uploaded project documents" not in plain["text"] and "UPLOADED DOCUMENTS" not in seen[-1]
    assert brief["text"] == plain["text"] + (digest if read else "")


# ---- one message that names the level and describes the product --------------


class _Drafts:
    """Names the level it reads in the first message and cites every turn as a feature."""

    def __init__(self, level_id):
        self.level_id = level_id
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages[1]["content"])
        cited = [int(line[1 : line.index("]")]) for line in self.seen[-1].splitlines() if line[:1] == "[" and line[1:2].isdigit()]
        return {"action": "draft_platform", "message": "Drafted.", "level": self.level_id, "features": cited}


@pytest.mark.parametrize("level_id", LEVELS)
def test_a_first_message_that_names_the_level_and_describes_the_product_is_the_brief(configured, level_id):
    """Owner's Handy build, 24 Dec: the whole description stood in the message that named the
    level, the brief kept only what came after it, and the build was started on the word "Yes"."""
    told = f"Let build {level_id} level platform for handy. Customers post jobs, contractors bid, 5 % platform fee"
    session, model = cs.ChatSession(), _Drafts(level_id)
    first = chat.chat_turn(session, told, model)
    brief = first.chat_brief
    assert first.message.startswith("Drafted.")  # and at a level with a number of questions, what is still open
    assert f"[0] {told}" in model.seen[-1]
    assert architect_draft.user_lines(brief) == [told] and brief["features"] == [{"turn_index": 0, "text": told}]
    later = chat.chat_turn(session, "Yes", model).chat_brief
    taught = levels.asking_for(level_id) is not None
    assert architect_draft.user_lines(later) == [told, "Yes\n(said in answer to: Drafted.)" if taught else "Yes"]
    # both sides: a "Yes" says nothing without what it answers
    assert later["text"].startswith(f"User: {told}\nFloor: {first.message}\nUser: Yes")
    asked = architect_draft.draft_messages(later, level_id, [])[1]["content"]
    assert f"1. {told}" in asked and f"Floor: {first.message}\nUser: Yes" in asked


@pytest.mark.parametrize("level_id,told,rule", [
    ("pilot", "Lend tools to the members of a club", "a tool goes out only when the last borrower has returned it"),
    ("prototype", "Book the rooms of a music school", "a room is held for one hour at the most"),
    ("production", "Record the hives of a beekeeper", "no honey is sold from a hive under treatment"),
])
def test_the_architect_is_given_the_words_the_user_approved(configured, level_id, told, rule):
    """A real pilot: the chat put its own rules in the blueprint, the user approved it, and
    the order said that the user had stated no rules. The brief ended before that message."""
    said = f"Blueprint drafted. I chose one rule: {rule}."
    session = cs.ChatSession(level=level_id)
    reply = chat.chat_turn(session, told, lambda _m: {"action": "draft_platform", "message": said, "features": [0]})
    assert reply.message.startswith(said) and chat.Control.approve in reply.controls
    asked = architect_draft.draft_messages(reply.chat_brief, level_id, [])[1]["content"]
    assert f"User: {told}\nFloor: {said}\n\n{chat.APPROVED}" in asked and asked.count(rule) == 1
    assert architect_draft.user_lines(reply.chat_brief) == [told]  # said by the chat, never the user's own words
    # the next draft stands in the place of the first: one approval, on the words said last
    other = chat.chat_turn(session, "Shorter, please", lambda _m: {"action": "draft_platform", "message": "Now without it.", "features": [0]})
    text = other.chat_brief["text"]
    assert text.count(chat.APPROVED) == 1 and f"Floor: Now without it.\n\n{chat.APPROVED}" in text


@pytest.mark.parametrize("level_id,told", [(LEVELS[0], "A diary for one gardener"), (LEVELS[1], "A jobs board for plumbers")])
def test_a_session_read_back_after_a_restart_keeps_what_was_said(configured, level_id, told):
    from types import SimpleNamespace

    from app.factory.flow_adapter import flow_chat_session_from_state

    state = SimpleNamespace(
        chat_history=[{"role": "user", "content": told}, {"role": "assistant", "content": "Noted."}],
        product_design=SimpleNamespace(build_level=level_id),
    )
    brief = chat.chat_turn(flow_chat_session_from_state(state), "add an audit trail", _Drafts("")).chat_brief
    assert architect_draft.user_lines(brief) == [told, "add an audit trail"]


@pytest.mark.parametrize("first,second", [(LEVELS[0], LEVELS[1]), (LEVELS[1], LEVELS[2])])
def test_another_level_keeps_the_description(configured, first, second):
    session = cs.ChatSession()
    chat.chat_turn(session, "A jobs board for plumbers", _Drafts(first))
    brief = chat.chat_turn(session, f"make it {second}", _Drafts(second)).chat_brief
    assert brief["level"] == second
    assert [line.split("\n")[0] for line in architect_draft.user_lines(brief)] == ["A jobs board for plumbers", f"make it {second}"]


@pytest.mark.parametrize("reached,goes_on", [(39, False), (12, True)])
def test_the_count_of_features_is_there_after_a_restart(configured, reached, goes_on):
    from types import SimpleNamespace

    from app.factory import flow_adapter

    pd = SimpleNamespace(build_level="production", features_reached=None, generation=None, blueprint=None)
    state = SimpleNamespace(chat_history=[{"role": "user", "content": "A diary for one gardener"}], product_design=pd)
    pd.features_reached = reached
    again = flow_adapter.flow_chat_session_from_state(state)
    assert again.features_so_far == reached
    ask = chat.Decision(chat.Action.ask_user, message="next?")
    assert (chat.decision_refusal(again, ask) is None) is goes_on


@pytest.mark.parametrize("level_id,told,later,file", [
    ("pilot", "Lend tools to the members of a club", "a member may hold two tools at most", "rules.txt"),
    ("prototype", "Book the rooms of a music school", "the big hall is closed on Mondays", "rooms.txt"),
])
def test_what_is_said_after_the_blueprint_is_in_the_order_the_build_gets(configured, level_id, told, later, file):
    """The chat may answer without drafting again; what the user said then reached nobody."""
    session = cs.ChatSession(level=level_id)
    drafted = chat.chat_turn(session, told, lambda _m: {"action": "draft_platform", "message": "Here it is.", "features": [0]}).chat_brief
    assert chat.approved_brief(session) == drafted  # nothing was said since: the brief as it was drafted
    chat.chat_turn(session, later, lambda _m: {"action": "reply", "message": "Noted."})
    session.uploaded_digest = f"\n\ndocument:{file}:\nthe words of the file"
    brief = chat.approved_brief(session)
    assert [line.split("\n")[0] for line in architect_draft.user_lines(brief)] == [told, later]
    assert architect_draft.user_lines(drafted) == [told] and session.chat_brief is drafted
    asked = architect_draft.draft_messages(brief, level_id, [])[1]["content"]
    said = asked.split("BRIEF (the whole chat, both sides):")[1]
    assert f"{chat.APPROVED}" in said and f"{chat.SAID_AFTER}\nUser: {later}\nFloor: Noted." in said
    reads = bool(levels.chat_uploads(level_id))
    assert (brief.get("documents") == session.uploaded_digest) is reads and asked.count("the words of the file") == int(reads)
    # a file alone, with no further word, is in it as well; and one taken back is out of it
    session.conversation = session.conversation[:2]
    session.chat_brief = {**drafted, "documents": "old", "text": drafted["text"] + "old"}
    alone = chat.approved_brief(session)
    assert alone["text"] == drafted["text"] + (session.uploaded_digest if reads else "")
    assert alone.get("documents") == (session.uploaded_digest if reads else None)
