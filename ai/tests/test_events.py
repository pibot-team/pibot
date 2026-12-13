"""늦음·웨이팅·피곤·문 닫음 재계획 (#10). 샘플 서쪽 하루:
아르떼(10:00, 지남) → 갈치조림(12:00, 예약) → 협재(13:11) → 한림공원(14:18) → 새별오름(16:05)"""

import datetime as dt

import pytest

from app.agent import entry, graph
from app.agent.kinds import kind
from app.sample import load_places
from app.schemas import tools as t
from app.tools.mock import MockToolbox
from tests.test_replan import GALLERY, reserve_lunch

WEST = t.LatLng(lat=33.39, lng=126.24)


@pytest.fixture(scope="module")
def trip():
    req = t.TripRequest(region="jeju", start_date="2026-11-03", end_date="2026-11-03", pace="relaxed")
    return graph.run_planning(req, MockToolbox()).trip


@pytest.fixture(scope="module")
def tools():
    return MockToolbox(places=(*load_places(), GALLERY))


def at(h, m=0):
    return dt.datetime(2026, 11, 3, h, m)


def ask(trip, tools, **ev):
    ev.setdefault("location", WEST)
    return entry.replan(t.ReplanIn(trip=trip, event=t.TripEvent(**ev)), tools).options


def names(trip):
    return [s.place.name for s in trip.days[0].stops]


def keeps_past_and_fixed(trip, option, now):
    before = {s.id: s for s in trip.days[0].stops}
    after = {s.id: s for s in option.trip.days[0].stops}
    past = [s for s in before.values() if s.end <= now]
    fixed = [s for s in before.values() if s.fixed]
    return all(after.get(s.id) == s for s in past + fixed)


def no_errors(option):
    return not [v for v in option.violations if v.severity == "error"]


def test_delay_pushes_or_drops_one(trip, tools):
    opts = ask(trip, tools, type="delay", at=at(14, 15), minutes=30)
    push, drop = opts
    assert "밀기" in push.label.split(" (이동")[0]
    assert names(push.trip) == names(trip)  # 같은 곳, 시각만 밀림
    assert push.trip.days[0].stops[-1].start > trip.days[0].stops[-1].start
    gone = set(names(trip)) - set(names(drop.trip))
    assert len(gone) == 1 and "빼고" in drop.label.split(" (이동")[0]
    assert set(drop.changed_stop_ids) >= {s.id for s in trip.days[0].stops if s.place.name in gone}
    for o in opts:
        assert keeps_past_and_fixed(trip, o, dt.time(14, 15)) and no_errors(o)


def test_delay_at_current_stop_stays_longer(trip, tools):
    hyeopjae = trip.days[0].stops[2]
    opts = ask(trip, tools, type="delay", at=at(13, 30), minutes=30,
               location=t.LatLng(lat=hyeopjae.place.lat, lng=hyeopjae.place.lng))
    stay = next(s for s in opts[0].trip.days[0].stops if s.id == hyeopjae.id)
    assert stay.start == hyeopjae.start and stay.end == dt.time(14, 41)


def test_waiting_wait_or_go_elsewhere(trip, tools):
    park = trip.days[0].stops[3]
    opts = ask(trip, tools, type="waiting", at=at(14, 18), minutes=40, place_id=park.place.id,
               location=t.LatLng(lat=park.place.lat, lng=park.place.lng))
    wait = opts[0]
    assert "기다리고" in wait.label.split(" (이동")[0]
    first = next(s for s in wait.trip.days[0].stops if s.place.id == park.place.id)
    assert first.start >= dt.time(14, 58)
    for o in opts:
        assert keeps_past_and_fixed(trip, o, dt.time(14, 18)) and no_errors(o)


def test_planned_lunch_is_not_a_reservation(trip):
    lunch = trip.days[0].stops[1]
    assert lunch.start == dt.time(12) and not lunch.fixed


def test_waiting_at_lunch_keeps_lunch_time(trip, tools):
    lunch = trip.days[0].stops[1]
    opts = ask(trip, tools, type="waiting", at=at(12), minutes=40, place_id=lunch.place.id,
               location=t.LatLng(lat=lunch.place.lat, lng=lunch.place.lng))
    assert opts and "기다리고" in opts[0].label.split(" (이동")[0]
    for o in opts:
        meal = [s for s in o.trip.days[0].stops if s.place.category == lunch.place.category]
        assert meal and dt.time(11) <= meal[0].start <= dt.time(14, 30), o.label.split(" (이동")[0]
        assert no_errors(o)


def test_waiting_at_reserved_stop_gives_only_drop_options(trip, tools):
    booked = reserve_lunch(trip)
    lunch = booked.days[0].stops[1]
    # 예약은 못 바꾼다. 그래도 0개 대신 새 장소 없이 빼는 안 (대체 사다리)
    got = ask(booked, tools, type="waiting", at=at(12), minutes=40, place_id=lunch.place.id)
    assert got and all("빼고" in o.label for o in got)


def test_tired_rest_at_cafe_next_or_finish_early(trip, tools):
    cafe, short = ask(trip, tools, type="tired", at=at(13))
    nxt = cafe.trip.days[0].stops[2]
    assert kind(nxt.place) == "카페" and "쉬기" in cafe.label.split(" (이동")[0]  # 다음 곳 자리에 카페
    assert len(short.trip.days[0].stops) < len(trip.days[0].stops)
    assert short.trip.days[0].stops[-1].end < trip.days[0].stops[-1].end
    assert "일찍 마무리" in short.label.split(" (이동")[0]
    for o in (cafe, short):
        assert keeps_past_and_fixed(trip, o, dt.time(13)) and no_errors(o)


def test_closed_swap_same_kind_or_skip(trip, tools):
    gone = trip.days[0].stops[4]
    opts = ask(trip, tools, type="closed", at=at(11, 30), place_id=gone.place.id)
    assert opts and all(gone.place.id not in [s.place.id for s in o.trip.days[0].stops] for o in opts)
    assert "빼고" in opts[-1].label.split(" (이동")[0] and gone.id in opts[-1].changed_stop_ids
    for o in opts:
        assert keeps_past_and_fixed(trip, o, dt.time(11, 30)) and no_errors(o)


def test_closed_when_just_arrived_reopens_that_stop(trip, tools):
    park = trip.days[0].stops[3]
    opts = ask(trip, tools, type="closed", at=at(14, 19),
               location=t.LatLng(lat=park.place.lat, lng=park.place.lng))
    assert opts and all(park.place.id not in [s.place.id for s in o.trip.days[0].stops] for o in opts)


def test_closed_swaps_to_same_kind_when_there_is_one(trip):
    near = GALLERY.model_copy(update={"id": "t-gallery2", "name": "한림 실내 전시관 2", "lat": 33.401})
    tools = MockToolbox(places=(*load_places(), GALLERY, near))
    opts = ask(trip, tools, type="closed", at=at(9), place_id=trip.days[0].stops[0].place.id)
    gone = trip.days[0].stops[0]
    swaps = [o for o in opts if "바꾸기" in o.label.split(" (이동")[0]]
    assert swaps
    for o in swaps:
        new = [s.place for s in o.trip.days[0].stops if s.id not in {x.id for x in trip.days[0].stops}]
        assert [p.category for p in new] == [gone.place.category], o.label.split(" (이동")[0]


def test_label_particle():
    from app.agent.events import _ro

    assert _ro("한림공원") == "한림공원으로"
    assert _ro("오션뷰 카페") == "오션뷰 카페로"
    assert _ro("제주 한라산") == "제주 한라산으로"
    assert _ro("모래비 커피로스터스＆베이커리") == "모래비 커피로스터스＆베이커리로"
    assert _ro("구들") == "구들로"
