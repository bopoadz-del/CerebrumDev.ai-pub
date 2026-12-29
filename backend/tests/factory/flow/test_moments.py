"""A sample told from the day of the test (``moments``), from the plan to the product.

Two invented products with a rule about time: ``sites`` (a datetime, a token, records under a
parent; it answers a time with a Z) takes no visit of the future and none of the last week,
``tides`` (a date, no framework) takes no reading of the future and none older than a month.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.factory.flow import level_checks as lc
from app.factory.flow import moments, qa_story, rules, work_plan
from app.factory.flow.qa_story import Story
from app.factory.flow.work_plan import PlannedRoute

from .test_level_checks import _asking_product, _check, serve  # noqa: F401 - serve is a fixture
from .test_qa_gen import PRODUCTS, _by_key, _failed, _name, _run
from .test_step4_prompt_source import _messages

UTC = timezone.utc
NOW = datetime(2027, 2, 27, 22, 15, 30, tzinfo=UTC)


@pytest.mark.parametrize("value,type_name,sent", [
    ({"day": -8}, "date", "2027-02-19"), ({"day": 2}, "date", "2027-03-01"), ({"day": 0}, "date", "2027-02-27"),
    ({"day": 0}, "datetime", "2027-02-27T22:15:30+00:00"), ({"day": -365}, "datetime", "2026-02-27T22:15:30+00:00"),
    ({"day": 3, "time": "10:30"}, "datetime", "2027-03-02T10:30:00+00:00"), ({"day": 3660}, "date", "2037-03-06"),
    ("2024-03-09", "date", "2024-03-09"), ({"day": -8}, "object", {"day": -8}), ({"day": "x"}, "text", {"day": "x"}), (7, "number", 7),
])
def test_a_value_is_sent_as_the_day_makes_it(value, type_name, sent):
    assert moments.at(value, type_name, NOW) == sent
    assert moments.at(value, type_name, NOW.astimezone(timezone(timedelta(hours=9)))) == sent  # the same moment elsewhere


BAD = [
    ({}, "date"), ({"time": "10:30"}, "datetime"), ({"day": 1, "hour": 2}, "datetime"), ({"day": 1, "time": "10:30"}, "date"),
    ({"day": 3661}, "date"), ({"day": -3661}, "datetime"), ({"day": 1.5}, "date"), ({"day": "1"}, "datetime"), ({"day": True}, "date"),
    ({"day": 1, "time": "25:00"}, "datetime"), ({"day": 1, "time": 10}, "datetime"), ({"day": 1, "time": None}, "datetime"),
    ({"day": 1, "time": "10:30+04:00"}, "datetime"),
]


@pytest.mark.parametrize("value,type_name", BAD)
def test_a_form_the_tests_cannot_send_is_refused_by_the_plan_check_too(value, type_name):
    with pytest.raises(ValueError):
        moments.at(value, type_name, NOW)
    assert work_plan.value_fits(value, type_name) is False
    route = PlannedRoute(method="POST", path="/a", file="a.py", purpose="x", request=["on"], request_types={"on": type_name}, sample={"on": value})
    assert any("'on' is not of its declared type" in fault for fault in work_plan._check_sample(route))
    route.sample["on"] = {"day": -8}
    assert list(work_plan._check_sample(route)) == []


@pytest.mark.parametrize("type_name", ["date", "text"])
def test_a_now_without_a_zone_is_no_now(type_name):
    with pytest.raises(ValueError, match="no time zone"):
        moments.at({"day": 1}, type_name, NOW.replace(tzinfo=None))


# ---- through the real Tester ------------------------------------------------


def _sites(sample):
    plan = PRODUCTS["sites"].plan()
    for key in ("POST /sites/{site_id}/visits", "GET /sites/{site_id}/visits/{visit_id}"):
        route = _by_key(plan, key)
        route.reply.append("at")
        route.reply_types["at"] = "datetime"
    make = _by_key(plan, "POST /sites/{site_id}/visits")
    make.request.append("at"), make.required.append("at")
    make.request_types["at"], make.sample["at"] = "datetime", sample
    main = PRODUCTS["sites"].files["main.py"]
    for old, new in (
        ("import re\n", "import re\nfrom datetime import datetime, timedelta, timezone\n"),
        ('    note: str = ""\n', '    note: str = ""\n    at: datetime\n'),
        ('    visits = store.load("visits")\n', '    waited = datetime.now(timezone.utc) - b.at\n    if waited < timedelta(days=7):\n'
         '        raise HTTPException(status_code=422, detail="a visit is entered after a week")\n    visits = store.load("visits")\n'),
        ('"note": b.note}', '"note": b.note, "at": b.at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}'),
    ):
        assert main.count(old) == 1, old
        main = main.replace(old, new)
    return plan, "main.py", {**PRODUCTS["sites"].files, "main.py": main}


def _tides(sample):
    plan = PRODUCTS["tides"].plan()
    for key in ("POST /readings", "GET /readings/{reading_id}"):
        route = _by_key(plan, key)
        route.reply.append("taken_on")
        route.reply_types["taken_on"] = "date"
    _by_key(plan, "POST /readings").sample["taken_on"] = sample
    app = PRODUCTS["tides"].files["app.py"]
    for old, new in (
        ('            datetime.date.fromisoformat(sent.get("taken_on", "2024-01-01"))\n',
         '            on = datetime.date.fromisoformat(sent["taken_on"])\n            old = (datetime.datetime.now(datetime.timezone.utc).date() - on).days\n'
         '            if not 0 <= old <= 30: raise ValueError("a reading of this month")\n'),
        ('"metres": metres}', '"metres": metres, "taken_on": on.isoformat()}'),
    ):
        assert app.count(old) == 1, old
        app = app.replace(old, new)
    return plan, "app.py", {**PRODUCTS["tides"].files, "app.py": app}


STORIES = {
    "sites": {"id": "two_visits", "covers": [{"capability_id": "visits", "requirement": 0}], "steps": [
        {"name": "early", "call": "POST /sites/{site_id}/visits", "send": {"at": {"day": -3}}, "outcome": "refused"},
        {"name": "late", "call": "POST /sites/{site_id}/visits", "send": {"at": {"day": -9, "time": "06:45"}}},
        {"name": "read", "call": "GET /sites/{site_id}/visits/{visit_id}", "expect": [{"field": "at", "equals": {"day": -9, "time": "06:45"}}]}]},
    "tides": {"id": "two_readings", "covers": [{"capability_id": "log", "requirement": 0}], "steps": [
        {"name": "early", "call": "POST /readings", "send": {"taken_on": {"day": 1}}, "outcome": "refused"},
        {"name": "late", "call": "POST /readings", "send": {"taken_on": {"day": -30}}},
        {"name": "read", "call": "GET /readings/{reading_id}", "expect": [{"field": "taken_on", "equals": {"day": -30}}]}]},
}
# (name, product, a relative sample a right product takes, one it refuses, the planted fault: the day kept is another)
CASES = {
    "sites": (_sites, {"day": -8}, {"day": -6}, ("b.at.astimezone", "(b.at + timedelta(days=1)).astimezone"), "test_route_post_sites_site_id_visits"),
    "tides": (_tides, {"day": -8}, {"day": 2}, ("on.isoformat()", "(on + datetime.timedelta(days=1)).isoformat()"), "test_route_post_readings"),
}


@pytest.mark.parametrize("name", list(CASES))
def test_a_rule_about_time_is_kept_and_a_sample_told_from_the_day_goes_through(tmp_path, name):
    made, right, _wrong, (old, new), route_test = CASES[name]
    plan, file, files = made(right)
    story = Story.model_validate(copy.deepcopy(STORIES[name]))
    assert qa_story.story_faults([story], plan) == []
    (tmp_path / "right").mkdir(), (tmp_path / "wrong").mkdir()
    good = _run(tmp_path / "right", PRODUCTS[name], files=files, plan=plan, stories=[story])
    assert good.status == "PASS" and good.notes == [], [(r.item_id, r.unmet) for r in good.results + good.notes if r.unmet]
    bad = _run(tmp_path / "wrong", PRODUCTS[name], files={**files, file: files[file].replace(old, new)}, plan=plan, stories=[story])
    # The day it keeps is another one, so the record it took is not there as it was sent either.
    twice = route_test.replace("test_route_", "test_twice_")
    assert route_test in _failed(bad) and [_name(note) for note in bad.notes] == [f"test_story_{story.id}", twice]
    told = moments.at(story.steps[2].expect[0].equals, "datetime" if name == "sites" else "date", datetime.now(UTC))
    assert f"not {told!r}" in bad.notes[0].unmet[0] and "{'day'" not in bad.notes[0].unmet[0]


@pytest.mark.parametrize("name", list(CASES))
@pytest.mark.parametrize("fixed", [False, True])
def test_a_sample_the_rule_refuses_fails_its_route(tmp_path, name, fixed):
    """A date written once is refused on every later day: what the plan of a real product had."""
    made, _right, wrong, _fault, route_test = CASES[name]
    plan, _file, files = made(("2999-01-01T08:00:00+00:00" if name == "sites" else "2024-03-09") if fixed else wrong)
    assert route_test in _failed(_run(tmp_path, PRODUCTS[name], files=files, plan=plan))


# ---- who reads a sample besides --------------------------------------------


@pytest.mark.parametrize("name", list(CASES))
def test_the_plans_text_says_what_the_form_means_and_only_where_it_stands(name):
    made, right, *_ = CASES[name]
    key = "POST /sites/{site_id}/visits" if name == "sites" else "POST /readings"
    said = 'There {"day": n} is the day n days after the day of the call'
    assert said in work_plan._fields(_by_key(made(right)[0], key)) and json.dumps(right) in work_plan._fields(_by_key(made(right)[0], key))
    assert said not in work_plan._fields(_by_key(made("2024-03-09")[0], key))


@pytest.mark.parametrize("day", [datetime(2028, 2, 29, 1, tzinfo=UTC), datetime(2030, 12, 31, 23, 59, tzinfo=UTC)])
@pytest.mark.parametrize("level", ["prototype", "pilot"])
def test_the_planning_writer_is_told_the_day_and_the_build_pass_is_not(monkeypatch, day, level):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return day.astimezone(tz)

    monkeypatch.setattr(moments, "datetime", Clock)
    today = f"Today is {day.date().isoformat()}."
    assert _messages(level=level)[0]["content"].count(today) == 1
    assert today not in _messages(level=level, rules=rules.BUILD_RULES_BLOCK)[0]["content"]


@pytest.mark.parametrize("shape", ["flat", "desk"])
@pytest.mark.parametrize("told", [{"day": -2, "time": "09:00"}, {"day": 5, "time": "17:30"}])
def test_the_running_product_is_asked_with_the_real_day(serve, tmp_path, monkeypatch, shape, told):  # noqa: F811
    product = _asking_product(serve, tmp_path, shape)
    route = product.plan.routes[0]
    route.sample, route.request_types = {**route.sample, "since": told}, {"question": "text", "since": "datetime"}
    sent, real = [], lc.send
    monkeypatch.setattr(lc, "send", lambda p, base, r, path, headers, fields, **k: (sent.append(fields) if r is route else None)
                        or real(p, base, r, path, headers, {"question": fields["question"]} if r is route else fields, **k))
    assert lc.run_check(_check("question_answers_with_no_model"), product).status == "passed"
    assert [fields["since"] for fields in sent] == [moments.at(told, "datetime", datetime.now(UTC))]


@pytest.mark.parametrize("kind,right,wrong", [
    ("whole_number", 3, True), ("whole_number", 0, 2.5), ("number", 2.5, True), ("boolean", False, 0), ("text", "x", {"day": 1}),
    ("id_ref", 7, True), ("list", [], {}), ("object", {}, []), ("file", {"filename": "a.txt", "content": "x"}, {"filename": "a.txt"}),
])
def test_the_other_types_take_what_they_took_before(kind, right, wrong):
    assert work_plan.value_fits(right, kind) is True and work_plan.value_fits(wrong, kind) is False
