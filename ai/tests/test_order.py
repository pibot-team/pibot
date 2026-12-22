import datetime as dt
from types import SimpleNamespace

from app.agent.graph import run_planning
from app.agent.order import LUNCH_FROM, arrange_in_order
from app.agent.select import LLMSelector, _Picks, prompt
from app.sample import load_places
from app.schemas import tools as t
from app.tools.mock import MockToolbox

DAY = dt.date(2026, 11, 3)  # 화요일
T = dt.time


def place(pid, **kw):
    base = next(p for p in load_places() if p.id == pid)
    return base.model_copy(update=kw)


def sights_and_meal():
    places = load_places()
    sights = [p for p in places if p.category != "음식점" and p.hours is not None][:4]
    meal = next(p for p in places if p.category == "음식점")
    return sights, meal


# ---------------------------------------------------------------- 순서대로 배치

def test_keeps_given_order_and_times_follow():
    sights, meal = sights_and_meal()
    order = [sights[0], meal, sights[1], sights[2]]
    day, skipped = arrange_in_order(MockToolbox(), DAY, T(10), order)
    if skipped:
        names = {p.id for p, _ in skipped}
        order = [p for p in order if p.id not in names]
    assert [s.place.id for s in day.stops] == [p.id for p in order]
    assert len(day.legs) == len(day.stops) - 1
    for a, b, leg in zip(day.stops, day.stops[1:], day.legs):
        assert b.start >= a.end
        assert (b.start.hour * 60 + b.start.minute) - (a.end.hour * 60 + a.end.minute) >= leg.minutes


def test_meal_waits_for_lunch_time():
    _, meal = sights_and_meal()
    day, skipped = arrange_in_order(MockToolbox(), DAY, T(9, 30), [meal.model_copy(update={"hours": None})])
    assert not skipped
    assert day.stops[0].start == LUNCH_FROM


def test_sight_waits_out_break_time():
    from app.hours.model import Break, Hours, HoursRule
    sights, _ = sights_and_meal()
    rule = HoursRule(open=T(9), close=T(20), breaks=[Break(start=T(10), end=T(12))])
    sight = sights[0].model_copy(update={"hours": Hours(status="known", rules=[rule]), "closed_weekdays": []})
    day, skipped = arrange_in_order(MockToolbox(), DAY, T(10, 30), [sight])
    assert not skipped
    assert day.stops[0].start == T(12)


def test_meal_too_late_is_skipped_with_reason():
    _, meal = sights_and_meal()
    day, skipped = arrange_in_order(MockToolbox(), DAY, T(14), [meal.model_copy(update={"hours": None})])
    assert day.stops == []
    assert "점심 시간" in skipped[0][1]


def test_closed_day_is_skipped():
    sights, _ = sights_and_meal()
    closed = sights[0].model_copy(update={"closed_weekdays": [DAY.weekday()]})
    day, skipped = arrange_in_order(MockToolbox(), DAY, T(10), [closed, sights[1]])
    assert [s.place.id for s in day.stops] == [sights[1].id]
    assert skipped[0] == (closed, "이날 쉼")


# ---------------------------------------------------------------- LLM 이 순서까지

class FakeClient:
    def __init__(self, picks):
        self.picks = list(picks)
        self.prompts = []
        self.messages = self

    def parse(self, model, max_tokens, messages, output_format):
        text = messages[0]["content"]
        self.prompts.append(text)
        ids = self.picks.pop(0)(text) if self.picks else []
        return SimpleNamespace(parsed_output=_Picks(days=[{"date": DAY.isoformat(), "place_ids": ids}]),
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def ids_under(text, section):
    lines = text.splitlines()
    out = []
    for line in lines[lines.index(section) + 1:]:
        if " | " not in line:
            break
        out.append(line.split(" | ")[0])
    return out


def req():
    return t.TripRequest(region="jeju", start_date=DAY, end_date=DAY, pace="relaxed")


def test_prompt_asks_for_visit_order_with_location():
    def pick(text):
        return []

    client = FakeClient([pick])
    run_planning(req(), MockToolbox(), LLMSelector(client=client), max_replan=0)
    text = client.prompts[0]
    assert "방문하는 순서대로" in text and "| 위치" in text
    first = next(line for line in text.splitlines() if line.startswith(ids_under(text, "관광지 후보:")[0]))
    assert first.rsplit(" | ", 1)[1].endswith("km") or first.endswith("중심")
    # 순서 모드가 아니면 순서 지시가 없다
    assert "방문하는 순서대로" not in prompt(req(), [], ordered=False)


def test_trip_follows_llm_order():
    seen = {}

    def pick(text):
        sights = ids_under(text, "관광지 후보:")[:3]
        meal = ids_under(text, "식당 후보:")[0]
        seen["order"] = [sights[0], meal, sights[1], sights[2]]
        return seen["order"]

    out = run_planning(req(), MockToolbox(), LLMSelector(client=FakeClient([pick])), max_replan=0)
    placed = [s.place.id for s in out.trip.days[0].stops]
    # 넣은 장소들은 LLM 이 쓴 순서 그대로 (개수가 모자라 규칙으로 채운 곳은 뒤에)
    assert [i for i in placed if i in seen["order"]] == [i for i in seen["order"] if i in placed]
    assert len(placed) >= 3


def test_unplaced_place_triggers_repick_with_reason():
    def late_meal(text):
        # 식당을 맨 뒤에 둬서 점심 시간을 넘긴다
        return [*ids_under(text, "관광지 후보:")[:3], ids_under(text, "식당 후보:")[0]]

    def fixed(text):
        assert "못 넣음" in text and "점심 시간" in text
        sights = ids_under(text, "관광지 후보:")
        meal = ids_under(text, "식당 후보:")[0]
        keep = [line.split("(")[0] for line in text.split("유지: ")[1].splitlines()[0].split(", ")]
        return [keep[0], meal, *keep[1:], *sights[:1]]

    client = FakeClient([late_meal, fixed])
    out = run_planning(req(), MockToolbox(), LLMSelector(client=client), max_replan=1)
    assert len(client.prompts) == 2
    assert any(s.place.category == "음식점" for s in out.trip.days[0].stops)
