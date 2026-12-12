"""비행기 시간대로 정하는 하루 일정 시간, 저녁 식사 (첫날·마지막 날)."""

import datetime as dt

import pytest

from app.agent import entry
from app.agent.graph import run_planning
from app.agent.order import arrange_in_order
from app.agent.select import LLMSelector
from app.agent.validator import check_day
from app.agent.window import day_window
from app.sample import load_places
from app.schemas import tools as t
from app.schemas.itinerary import Day, Place, Stop
from app.tools.mock import MockToolbox
from tests.test_order import FakeClient, ids_under

D0 = dt.date(2026, 11, 3)
T = dt.time
# 샘플엔 구역마다 식당이 하나뿐이라 서쪽 저녁 식당을 하나 더
DINNER = Place(id="t-dinner", name="한림 흑돼지", lat=33.41, lng=126.27, category="음식점",
               indoor="indoor", typical_stay_minutes=60)


def req(days=1, **kw):
    return t.TripRequest(region="jeju", start_date=D0, end_date=D0 + dt.timedelta(days=days - 1), **kw)


def tools():
    return MockToolbox(places=(*load_places(), DINNER))


@pytest.mark.parametrize("part, start, lunch, dinner", [
    ("morning", T(11), True, True),
    ("noon", T(14), False, True),
    ("afternoon", T(16), False, True),
    ("evening", T(18), False, True),
])
def test_arrive_part_sets_first_day_start(part, start, lunch, dinner):
    win = day_window(req(2, arrive_part=part), D0)
    assert (win.start, win.lunch, win.dinner) == (start, lunch, dinner)
    # 관광지는 저녁 전 시간만큼. 저녁에 도착하면 저녁만
    assert win.sights == {"morning": 4, "noon": 3, "afternoon": 1, "evening": 0}[part]
    assert day_window(req(2, arrive_part=part), D0 + dt.timedelta(days=1)).start == T(9, 30)


@pytest.mark.parametrize("part, end, lunch, sights", [
    ("morning", None, False, 0),
    ("noon", T(10, 30), False, 1),
    ("afternoon", T(13, 30), True, 2),
    ("evening", T(16), True, 4),
])
def test_depart_part_sets_last_day_end(part, end, lunch, sights):
    win = day_window(req(2, depart_part=part), D0 + dt.timedelta(days=1))
    assert win.empty == (end is None)
    if end:
        assert (win.end, win.lunch, win.dinner, win.sights) == (end, lunch, False, sights)


def test_pace_caps_sights_on_a_full_day():
    assert [day_window(req(pace=p), D0).sights for p in ("relaxed", "normal", "packed")] == [4, 5, 6]
    assert day_window(req(), D0).dinner


def test_full_day_gets_lunch_and_dinner():
    day = run_planning(req(), tools()).trip.days[0]
    meals = {s.meal: s for s in day.stops if s.meal}
    assert set(meals) == {"lunch", "dinner"}
    assert T(11) <= meals["lunch"].start <= T(14, 30)
    assert T(17) <= meals["dinner"].start <= T(20, 30)
    assert meals["lunch"].place.id != meals["dinner"].place.id
    assert not any(s.fixed for s in day.stops)  # 식사도 예약은 아님
    assert (day.start_at, day.end_at) == (T(9, 30), T(21))


def test_arrive_and_depart_parts_bound_the_days():
    trip = run_planning(req(2, arrive_part="afternoon", depart_part="afternoon"), tools()).trip
    first, last = trip.days
    assert first.stops and all(s.start >= T(16) for s in first.stops)
    assert last.stops and all(s.end <= T(13, 30) for s in last.stops)
    assert not [s for s in last.stops if s.meal == "dinner"]


def test_morning_departure_leaves_last_day_empty():
    trip = run_planning(req(2, depart_part="morning"), tools()).trip
    assert trip.days[1].stops == []
    assert trip.days[0].stops


def test_validator_flags_stop_outside_day_window():
    p = Place(id="p", name="장소", lat=33.4, lng=126.3)
    day = Day(date=D0, stops=[Stop(id="p", place=p, start=T(14), end=T(15))], end_at=T(13, 30))
    assert [v.type for v in check_day(day) if v.severity == "error"] == ["outside_day"]


def test_validator_warns_when_long_day_has_no_dinner():
    p = Place(id="p", name="장소", lat=33.4, lng=126.3)
    q = Place(id="q", name="장소2", lat=33.4, lng=126.3)
    r = Place(id="r", name="식당", lat=33.4, lng=126.3, category="음식점")
    stops = [Stop(id="p", place=p, start=T(9, 30), end=T(11)), Stop(id="r", place=r, start=T(12), end=T(13)),
             Stop(id="q", place=q, start=T(18), end=T(20))]
    assert [v.message for v in check_day(Day(date=D0, stops=stops)) if v.type == "missing_meal"] \
        == ["저녁 시간(17:00~20:30)에 식사 일정이 없음"]


def test_order_turns_second_meal_into_dinner_only_after_lunch():
    sample = {p.id: p for p in load_places()}
    lunch = sample["sample-r05"]
    day, skipped = arrange_in_order(tools(), D0, T(11), [lunch, DINNER], lunch=True, dinner=True)
    assert [(s.meal, s.start >= T(17, 30)) for s in day.stops] == [("lunch", False), ("dinner", True)]
    # 점심 전에 저녁부터 오면 몇 시간 기다리지 않고 못 넣는다
    day, skipped = arrange_in_order(tools(), D0, T(15), [lunch], lunch=True, dinner=True)
    assert not day.stops and "점심 시간" in skipped[0][1]


def test_replan_keeps_dinner_in_dinner_time():
    trip = run_planning(req(), tools()).trip
    event = t.TripEvent(type="delay", at=dt.datetime(2026, 11, 3, 14, 0), minutes=30,
                        location=t.LatLng(lat=33.39, lng=126.24))
    for o in entry.replan(t.ReplanIn(trip=trip, event=event), tools()).options:
        for s in o.trip.days[0].stops:
            if s.meal == "dinner":
                assert T(17) <= s.start <= T(20, 30)
        assert o.trip.days[0].end_at == T(21)


def test_llm_prompt_has_dinner_candidates_and_window():
    def pick(text):
        assert "일정 시간: 16:00~21:00" in text
        assert "식당 1곳(저녁)" in text
        return [*ids_under(text, "관광지 후보:")[:2], *ids_under(text, "저녁 식당 후보:")[:1]]

    client = FakeClient([pick])
    trip = run_planning(req(arrive_part="afternoon"), tools(), LLMSelector(client=client), max_replan=0).trip
    assert "식당 후보:" not in client.prompts[0].splitlines()  # 오후 도착이라 점심 후보는 없음
    assert [s.meal for s in trip.days[0].stops if s.meal] == ["dinner"]


DINNER2 = Place(id="t-dinner2", name="한림 고기국수", lat=33.405, lng=126.265, category="음식점",
                indoor="indoor", typical_stay_minutes=60)


def _ask(trip, **ev):
    ev.setdefault("location", t.LatLng(lat=33.39, lng=126.24))
    box = MockToolbox(places=(*load_places(), DINNER, DINNER2))
    return entry.replan(t.ReplanIn(trip=trip, event=t.TripEvent(**ev)), box).options


@pytest.mark.parametrize("kind, h", [("delay", 14), ("waiting", 13), ("tired", 14)])
def test_replan_options_end_with_dinner(kind, h):
    trip = run_planning(req(), tools()).trip
    for o in _ask(trip, type=kind, at=dt.datetime(2026, 11, 3, h), minutes=30):
        stops = o.trip.days[0].stops
        dinner = [i for i, s in enumerate(stops) if s.meal == "dinner"]
        assert not dinner or dinner[0] == len(stops) - 1, o.label  # 저녁 뒤엔 일정 없음
        for s in stops:
            if s.meal == "dinner":
                assert s.start >= T(17, 30)


def test_closed_dinner_on_afternoon_arrival_day_swaps_to_another_dinner():
    trip = run_planning(req(arrive_part="afternoon"), tools()).trip
    dinner = next(s for s in trip.days[0].stops if s.meal == "dinner")
    opts = _ask(trip, type="closed", at=dt.datetime(2026, 11, 3, 17, 0), place_id=dinner.place.id)
    swapped = [s for o in opts for s in o.trip.days[0].stops if s.meal == "dinner" and s.id != dinner.id]
    assert swapped and all(s.start >= T(17, 30) for s in swapped)
