import datetime as dt
import re
from types import SimpleNamespace

import pytest

from app.agent import entry, graph, replan
from app.sample import load_places
from app.schemas import tools as t
from app.schemas.itinerary import Place
from app.tools.mock import MockToolbox

AT = dt.datetime(2026, 11, 3, 11, 30)
WEST = t.LatLng(lat=33.39, lng=126.24)


@pytest.fixture(scope="module")
def trip():
    # 서쪽 하루: 아르떼(10시, 지남) → 갈치조림(12시, 예약) → 협재(실외) → 한림공원 → 새별오름(실외)
    req = t.TripRequest(region="jeju", start_date="2026-11-03", end_date="2026-11-03", pace="relaxed")
    return reserve_lunch(graph.run_planning(req, MockToolbox()).trip)


def reserve_lunch(trip):
    """일정 짜기는 점심을 예약으로 두지 않는다. 사용자가 점심을 예약한 경우로 만든다."""
    day = trip.days[0]
    stops = [s.model_copy(update={"fixed": True}) if s.start == dt.time(12) else s for s in day.stops]
    return trip.model_copy(update={"days": [day.model_copy(update={"stops": stops})]})


# 샘플엔 협재 근처 실내가 카페 하나뿐이라, 종류가 다른 실내 안을 보려고 하나 더
GALLERY = Place(id="t-gallery", name="한림 실내 전시관", lat=33.40, lng=126.26, category="문화시설",
                indoor="indoor", typical_stay_minutes=60)


def wet(rain):
    return MockToolbox(rain=rain, places=(*load_places(), GALLERY))


def rain_req(trip, at=AT, where=WEST):
    return t.ReplanIn(trip=trip, event=t.TripEvent(type="rain", at=at, location=where))


def stops(option):
    return option.trip.days[0].stops


def test_options_fix_rain_and_keep_past_and_fixed(trip):
    tools = wet({"west": {13, 14}})
    out = replan.replan_rain(rain_req(trip), tools)
    assert 2 <= len(out.options) <= 3
    before = trip.days[0].stops
    done = [s for s in before if s.start < AT.time()]
    fixed = [s for s in before if s.fixed]
    assert done and fixed
    for o in out.options:
        assert [v for v in o.violations if v.severity == "error"] == []
        assert stops(o)[: len(done)] == done
        assert all(f in stops(o) for f in fixed)
        changed = set(o.changed_stop_ids)
        assert not changed & {s.id for s in done + fixed}
        assert len(o.trip.days[0].legs) == len(stops(o)) - 1


def test_reorder_alone_when_it_is_enough(trip):
    # 13시에만 비 -> 협재를 한림공원 뒤로 미루면 됨
    out = replan.replan_rain(rain_req(trip), MockToolbox(rain={"west": {13}}))
    first = out.options[0]
    assert first.label.split(" (이동")[0].startswith("비 오는 동안 실내부터")
    before = {s.place.id for s in trip.days[0].stops}
    assert {s.place.id for s in stops(first)} == before


def test_problem_in_fixed_stop_does_not_block_options(trip):
    # 예약한 점심집이 사실 이날 쉬는 곳 -> 재계획으로 못 고치니 선택지는 그대로 나와야 함
    day = trip.days[0]
    closed = [s.model_copy(update={"place": s.place.model_copy(update={"closed_weekdays": [day.date.weekday()]})})
              if s.fixed else s for s in day.stops]
    bad = trip.model_copy(update={"days": [day.model_copy(update={"stops": closed})]})
    out = replan.replan_rain(rain_req(bad), wet({"west": {13, 14}}))
    assert len(out.options) >= 2


def test_leave_outdoor_stop_now_when_rain_starts_there(trip):
    # 협재(실외, 13:11~14:11)에 있는데 13:30에 비 -> 협재는 13:30에 끝, 나머지는 다시 짬
    hyeopjae = next(s for s in trip.days[0].stops if s.place.name == "협재해수욕장")
    at = dt.datetime(2026, 11, 3, 13, 30)
    out = replan.replan_rain(rain_req(trip, at=at), MockToolbox(rain={"west": {13, 14}}))
    assert out.options
    for o in out.options:
        cut = next(s for s in stops(o) if s.id == hyeopjae.id)
        assert (cut.start, cut.end) == (hyeopjae.start, dt.time(13, 30))
        assert hyeopjae.id in o.changed_stop_ids
        assert [v for v in o.violations if v.severity == "error"] == []


def test_indoor_or_dry_current_stop_is_not_cut(trip):
    # 한림공원(반반)에 있을 때는 그대로, 비 없는 쪽 실외도 그대로
    hallim = next(s for s in trip.days[0].stops if s.place.name == "한림공원")
    at = dt.datetime.combine(trip.days[0].date, hallim.start) + dt.timedelta(minutes=10)
    sit = replan.situation(rain_req(trip, at=at), MockToolbox(rain={"west": {14, 15}}))
    assert sit.cut is None and sit.done[-1] == hallim
    hyeopjae = next(s for s in trip.days[0].stops if s.place.name == "협재해수욕장")
    at = dt.datetime.combine(trip.days[0].date, hyeopjae.start) + dt.timedelta(minutes=10)
    sit = replan.situation(rain_req(trip, at=at, where=t.LatLng(lat=33.4, lng=126.8)), MockToolbox())
    assert sit.cut is None


def test_no_rain_conflict_gives_no_options(trip):
    # 실외 일정이 비 시간과 안 겹침
    out = replan.replan_rain(rain_req(trip, at=dt.datetime(2026, 11, 3, 17, 30)), MockToolbox())
    assert out.options == []


def test_dry_side_option_only_when_other_side_is_dry(trip, monkeypatch):
    # 샘플 동쪽은 한림에서 40분 넘게 걸려서, 거리와 상관없는 조건만 보려고 상한을 푼다
    monkeypatch.setattr(replan, "MAX_MOVE_MINUTES", 180)
    dry = replan.replan_rain(rain_req(trip), MockToolbox(rain={"west": {13, 14}}))
    assert any("동쪽" in o.label.split(" (이동")[0] for o in dry.options)
    wet = replan.replan_rain(rain_req(trip), MockToolbox(rain={"west": {13, 14}, "east": {13, 14}}))
    assert not any("동쪽" in o.label.split(" (이동")[0] for o in wet.options)


def test_reported_rain_counts_even_without_forecast(trip):
    # 예보는 없지만 사용자가 13시에 비 온다고 알림 -> 13~14시 실외는 피한다
    out = replan.replan_rain(rain_req(trip, at=dt.datetime(2026, 11, 3, 13, 0)), MockToolbox())
    assert out.options
    for o in out.options:
        for s in stops(o):
            if s.start >= dt.time(13) and s.place.indoor == "outdoor":
                assert s.start.hour >= 13 + replan.REPORTED_RAIN_HOURS


def test_cannot_replace_past_or_fixed_stop(trip):
    sit = replan.situation(rain_req(trip), MockToolbox(rain={"west": {13, 14}}))
    bench = replan.Workbench(sit, MockToolbox(rain={"west": {13, 14}}))
    some = bench.find_places()[0]["place_id"]
    for s in sit.done + [s for s in sit.todo if s.fixed]:
        assert bench.make_option({s.id: some})["ok"] is False


def test_find_places_same_kind_and_not_in_trip(trip):
    sit = replan.situation(rain_req(trip), MockToolbox(rain={"west": {13, 14}}))
    bench = replan.Workbench(sit, MockToolbox())
    used = {s.place.id for s in trip.days[0].stops}
    outdoor = next(s for s in sit.movable if s.place.indoor == "outdoor")
    found = bench.find_places(outdoor.id)
    assert found and all(f["indoor"] == "indoor" and f["category"] != "음식점" for f in found)
    assert not used & {f["place_id"] for f in found}


def test_free_time_goes_to_fill_gap_not_replan(trip):
    req = t.ReplanIn(trip=trip, event=t.TripEvent(type="free_time", at=AT, location=WEST))
    with pytest.raises(NotImplementedError):
        entry.replan(req, MockToolbox())


# ---------------------------------------------------------------- LLM

def _use(name, args, uid="u"):
    return SimpleNamespace(type="tool_use", id=uid, name=name, input=args)


class FakeClient:
    """messages.create 흉내. 정해둔 응답을 차례로 돌려주고, 받은 요청을 남긴다."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.messages = self

    def create(self, **kw):
        # messages 는 이후에 늘어나므로 그때 모습을 복사해 둔다
        self.requests.append({**kw, "messages": list(kw["messages"])})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        content = step(kw) if callable(step) else step
        return SimpleNamespace(stop_reason="tool_use", content=content,
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def _last_result(kw):
    import json
    return json.loads(kw["messages"][-1]["content"][0]["content"])


def test_llm_picks_replacement_and_writes_label(trip):
    tools = wet({"west": {13, 14}})
    conflict = "jeju-013"
    client = FakeClient([
        [_use("find_places", {"near_stop_id": conflict}, "u1")],
        # 찾은 것 중 첫 번째로 바꿔 본다
        lambda kw: [_use("make_option", {"replace": {conflict: _last_result(kw)[0]["place_id"]}}, "u2")],
        [_use("finish", {"options": [{"option_id": "o1", "label": "협재 대신 실내 전시"}]}, "u3")],
    ])
    llm = replan.LLMReplanner(client=client)
    out = replan.replan_rain(rain_req(trip), tools, llm)
    assert out.options[0].label.split(" (이동")[0] == "협재 대신 실내 전시"
    # 하나만 내서 규칙 선택지로 채움
    assert len(out.options) >= 2
    assert llm.calls == 3
    assert "협재" in client.requests[0]["messages"][0]["content"]
    for o in out.options:
        assert [v for v in o.violations if v.severity == "error"] == []


def test_llm_unknown_option_and_bad_tool_are_handled(trip):
    tools = MockToolbox(rain={"west": {13, 14}})
    client = FakeClient([
        [_use("drop_everything", {}, "u1")],
        lambda kw: [_use("finish", {"options": [{"option_id": "o99", "label": "없는 선택지"}]}, "u2")],
    ])
    out = replan.replan_rain(rain_req(trip), tools, replan.LLMReplanner(client=client))
    assert "없는 도구" in str(client.requests[1]["messages"][-1]["content"][0]["content"])
    assert out.options and all(o.label.split(" (이동")[0] != "없는 선택지" for o in out.options)


def test_llm_error_falls_back_to_rules(trip):
    tools = MockToolbox(rain={"west": {13, 14}})
    out = replan.replan_rain(rain_req(trip), tools, replan.LLMReplanner(client=FakeClient([RuntimeError("down")])))
    rules = replan.replan_rain(rain_req(trip), tools)
    assert [o.label.split(" (이동")[0] for o in out.options] == [o.label.split(" (이동")[0] for o in rules.options]


def test_llm_error_raises_when_strict(trip):
    tools = MockToolbox(rain={"west": {13, 14}})
    llm = replan.LLMReplanner(client=FakeClient([RuntimeError("down")]), strict=True)
    with pytest.raises(RuntimeError):
        replan.replan_rain(rain_req(trip), tools, llm)


def test_far_dry_side_is_not_offered(trip):
    # 한림에서 동쪽은 40분 넘게 걸려서 안 낸다. 대신 종류가 다른 근처 실내 안
    out = replan.replan_rain(rain_req(trip), wet({"west": {13, 14}}))
    assert not any("동쪽" in o.label.split(" (이동")[0] for o in out.options)
    labels = [o.label.split(" (이동")[0] for o in out.options]
    assert "비 맞는 곳을 근처 실내로 바꾸기" in labels and "다른 종류 실내로 바꾸기" in labels
    new = [{s.place.id for s in stops(o)} - {s.place.id for s in trip.days[0].stops} for o in out.options]
    assert len({frozenset(n) for n in new if n}) == len([n for n in new if n])


def test_make_option_rejects_far_move(trip):
    far = Place(id="t-far", name="성산 실내 전시관", lat=33.45, lng=126.92, category="문화시설",
                indoor="indoor", typical_stay_minutes=30)
    tools = MockToolbox(rain={"west": {13, 14}}, places=(*load_places(), far))
    bench = replan.Workbench(replan.situation(rain_req(trip), tools), tools)
    r = bench.make_option({"jeju-013": far.id})
    assert r["ok"] is False and "40분 넘음" in r["reason"]


def test_same_route_asked_once_per_request():
    # 순서를 여러 개 맞춰 봐도 같은 구간은 출발 시각이 달라도 한 번만 묻는다
    calls = []

    class Counting(MockToolbox):
        def travel_minutes(self, a, b, mode="car", date=None, at=None):
            calls.append(at)
            return super().travel_minutes(a, b, mode)

    tools = replan.OneRequest(Counting())
    a, b = t.LatLng(lat=33.4, lng=126.3), t.LatLng(lat=33.5, lng=126.5)
    first = tools.travel_minutes(a, b, "car", dt.date(2026, 11, 3), dt.time(10))
    again = tools.travel_minutes(a, b, "car", dt.date(2026, 11, 3), dt.time(15))
    assert first == again and len(calls) == 1
    assert tools.all_places() == Counting().all_places()


def test_rain_options_use_different_strategies(trip):
    # 바꾸기만 세 개가 아니라: 근처 실내 / 비 맞는 곳 빼기 / 다른 종류 실내
    out = replan.replan_rain(rain_req(trip), wet({"west": {13, 14}}))
    labels = [o.label.split(" (이동")[0] for o in out.options]
    assert labels[0] == "비 맞는 곳을 근처 실내로 바꾸기"
    assert any("빼고" in x for x in labels)
    dropped = next(o for o in out.options if "빼고" in o.label.split(" (이동")[0])
    names = {s.place.name for s in stops(dropped)}
    assert "협재해수욕장" not in names and "새별오름" not in names


def test_rain_now_offers_waiting_it_out_indoors(trip):
    # 실외(협재)에 있는데 지금 비 -> 근처 실내에 들렀다가 원래 일정대로 가는 안도 있다
    hyeopjae = next(s for s in trip.days[0].stops if s.place.name == "협재해수욕장")
    at = dt.datetime.combine(trip.days[0].date, hyeopjae.start) + dt.timedelta(minutes=10)
    here = t.LatLng(lat=hyeopjae.place.lat, lng=hyeopjae.place.lng)
    out = replan.replan_rain(rain_req(trip, at=at, where=here), wet({"west": {at.hour}}))
    rest = [o for o in out.options if "쉬었다 가기" in o.label.split(" (이동")[0]]
    assert rest
    later = [s for s in stops(rest[0]) if s.start >= at.time()]
    assert later[0].place.indoor == "indoor"


def test_slow_or_failing_directions_fall_back_to_rough_minutes():
    # 길찾기에 시간을 다 쓰거나 카카오가 계속 실패하면(한도 초과) 직선거리 어림에 여유를 얹어 쓴다
    class Kakao:
        failures = 0

    class Slow(MockToolbox):
        kakao = Kakao()

        def travel_minutes(self, a, b, mode="car", date=None, at=None):
            raise AssertionError("부르면 안 됨")

    a, b = t.LatLng(lat=33.4, lng=126.3), t.LatLng(lat=33.5, lng=126.5)
    late = replan.OneRequest(Slow(), budget=-1)
    rough = late.travel_minutes(a, b, "car", dt.date(2026, 11, 3), dt.time(10))
    assert late.rough and rough >= MockToolbox().travel_minutes(a, b) * 1.4

    class Failing(MockToolbox):
        kakao = Kakao()

        def travel_minutes(self, a, b, mode="car", date=None, at=None):
            self.kakao.failures += 1
            return super().travel_minutes(a, b, mode)

    tools = replan.OneRequest(Failing())
    for lng in (126.31, 126.32, 126.33):
        tools.travel_minutes(a, t.LatLng(lat=33.5, lng=lng), "car", dt.date(2026, 11, 3), dt.time(10))
    assert tools.rough and Failing.kakao.failures == 2


def test_option_label_shows_move_and_free_minutes(trip):
    out = replan.replan_rain(rain_req(trip), wet({"west": {13, 14}}))
    assert all(re.search(r"\(이동 \d+분, 여유 \d+분\)$", o.label) for o in out.options)
