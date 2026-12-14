"""어림값으로 짜고 최종 구간만 카카오로 확인하는 구조 (routes, confirm, budget)."""

import datetime as dt

from app.agent import confirm, entry, graph, replan
from app.schemas import tools as t
from app.tools.budget import Budget
from app.tools.mock import MockToolbox
from app.tools.real import RealToolbox
from app.tools.routes import RouteBook, careful_minutes, rough_minutes

A, B = t.LatLng(lat=33.4, lng=126.3), t.LatLng(lat=33.45, lng=126.4)
DAY = dt.date(2026, 11, 3)


class FakeKakao:
    """minutes 가 어림보다 extra 분 길게 답한다. 부른 횟수를 센다."""

    def __init__(self, extra=0, fail=False):
        self.extra, self.fail, self.calls, self.failures = extra, fail, 0, 0

    def minutes(self, a, b, date, at):
        self.calls += 1
        if self.fail:
            self.failures += 1
            return None
        return rough_minutes(a, b) + self.extra


def test_careful_is_ratio_plus_minutes():
    assert careful_minutes(A, B) == -(-rough_minutes(A, B) * 1.2 // 1) + 5


def test_book_uses_careful_until_confirmed_and_keeps_nothing_after():
    kakao = FakeKakao(extra=3)
    book = RouteBook(kakao)
    assert book.travel_minutes(A, B) == careful_minutes(A, B) and kakao.calls == 0
    real = book.confirm(A, B, "car", DAY, dt.time(10))
    assert real == rough_minutes(A, B) + 3 and book.travel_minutes(A, B) == real
    # 같은 요청 안에서는 다시 안 묻고, 새 요청(새 book)은 처음부터
    book.confirm(A, B, "car", DAY, dt.time(11))
    assert kakao.calls == 1
    assert RouteBook(kakao).travel_minutes(A, B) == careful_minutes(A, B)


def test_book_falls_back_on_failures_budget_and_time(tmp_path):
    failing = RouteBook(FakeKakao(fail=True))
    for lng in (126.31, 126.32, 126.33):
        failing.confirm(A, t.LatLng(lat=33.5, lng=lng), "car", DAY, dt.time(10))
    assert failing.kakao.calls == 2 and len(failing.rough) == 3
    late = RouteBook(FakeKakao(), seconds=-1)
    late.confirm(A, B, "car", DAY, dt.time(10))
    late.confirm(A, t.LatLng(lat=33.5, lng=126.5), "car", DAY, dt.time(10))
    assert late.kakao.calls == 0 and len(late.rough) == 2
    broke = RouteBook(FakeKakao(), budget=Budget(tmp_path / "b.json", dev_cap=0))
    assert broke.confirm(A, B, "car", DAY, dt.time(10)) == careful_minutes(A, B) and broke.kakao.calls == 0


def test_budget_dev_cap_beta_reserve_and_user_cap(tmp_path):
    path = tmp_path / "b.json"
    dev = Budget(path, env="eval", total=10, dev_cap=3)
    assert [dev.take() for _ in range(4)] == [True, True, True, False]
    beta = Budget(path, env="beta", total=10, dev_cap=3, user_cap=2)
    assert [beta.take("u1") for _ in range(3)] == [True, True, False]
    assert beta.take("u2") and beta.used()["total"] == 6
    # 베타 시작 뒤에는 개발 상한이 낮아진다
    assert Budget(path, env="dev", dev_cap=3, dev_cap_in_beta=1, beta_started=True).remaining() == 0


def plan_req():
    return t.TripRequest(region="jeju", start_date="2026-11-03", end_date="2026-11-03", pace="relaxed")


def test_plan_is_confirmed_with_few_calls_and_absorbs_small_delays():
    kakao = FakeKakao(extra=4)
    tools = RealToolbox(None, None, book=RouteBook(kakao))
    out = entry.plan_trip(plan_req(), tools)
    day = out.trip.days[0]
    # 최종 일정의 구간만 묻는다
    assert kakao.calls == len(day.stops) - 1
    assert [leg.minutes for leg in day.legs] == [rough_minutes(a.place, b.place) + 4
                                                 for a, b in zip(day.stops, day.stops[1:])]
    assert tools.book.stages == [1]
    assert not [v for v in out.violations if v.severity == "error"]


def test_retime_stage2_shrinks_stay_when_delay_hits_lunch():
    day = graph.run_planning(plan_req(), MockToolbox()).trip.days[0]
    lunch = next(i for i, s in enumerate(day.stops) if s.meal == "lunch")
    legs = [leg.minutes for leg in day.legs]
    # 점심 직전 구간이 길어져서 밀리기만 하면 14:40 도착 (검사기 점심 시간은 14:30까지)
    prev_end = day.stops[lunch - 1].end
    legs[lunch - 1] = 14 * 60 + 40 - (prev_end.hour * 60 + prev_end.minute)
    assert isinstance(confirm.retime(day, legs), str)
    assert isinstance(confirm.retime(day, legs, pull_upto=lunch), str)
    got = confirm.retime(day, legs, pull_upto=lunch, shrink=frozenset(range(lunch)))
    assert not isinstance(got, str) and got.stops[lunch].start <= dt.time(14, 30)
    assert got.stops[lunch - 1].end < prev_end


def test_replan_options_are_confirmed_and_labels_use_real_numbers():
    trip = graph.run_planning(plan_req(), MockToolbox()).trip
    hyeopjae = next(s for s in trip.days[0].stops if s.place.indoor == "outdoor" and s.start.hour >= 13)
    at = dt.datetime.combine(DAY, hyeopjae.start) - dt.timedelta(minutes=30)
    req = t.ReplanIn(trip=trip, event=t.TripEvent(type="rain", at=at, location=A))
    kakao = FakeKakao(extra=2)
    tools = RealToolbox(None, None, book=RouteBook(kakao), rain={"west": {at.hour, at.hour + 1}})
    out = entry.replan(req, tools)
    assert out.options and kakao.calls > 0
    for o in out.options:
        assert "(이동 " in o.label
        assert not [v for v in replan.check(replan.situation(req, tools), o.trip.days[0]) if v.severity == "error"
                    and v.type == "travel_time"]


def test_unfixable_option_is_dropped():
    trip = graph.run_planning(plan_req(), MockToolbox()).trip
    stops = trip.days[0].stops
    at = dt.datetime.combine(DAY, stops[1].start) - dt.timedelta(minutes=20)
    req = t.ReplanIn(trip=trip, event=t.TripEvent(type="delay", at=at, location=A, minutes=10))
    # 모든 구간이 3시간씩 걸린다고 답하면 어떤 선택지도 못 고친다 -> 다 빼고 예약만 남긴 안 하나 (0개는 안 냄)
    tools = RealToolbox(None, None, book=RouteBook(FakeKakao(extra=180)))
    opts = entry.replan(req, tools).options
    assert len(opts) == 1 and "예약만 남기기" in opts[0].label
    assert {s.place.id for s in opts[0].trip.days[0].stops} <= {s.place.id for s in stops}


def test_confirm_uses_given_check_and_drops_when_it_never_passes():
    # 재계획은 자기 검사기(쪽마다 비, 예약 규칙)를 넘긴다. 수리한 일정도 그 검사를 다시 통과해야 한다
    day = graph.run_planning(plan_req(), MockToolbox()).trip.days[0]
    book = RouteBook(FakeKakao(extra=0))
    seen = []

    def bad(d):
        seen.append(d)
        return [d.stops[-1].id]  # 예: 당기거나 줄였더니 실외가 비 시간에 들어감

    got, stage = confirm.confirm_day(day, book, "car", None, 0, None, None, bad)
    assert got is None and stage == 3 and len(seen) >= 2


def test_stage2_shrinks_only_stops_before_the_broken_one():
    day = graph.run_planning(plan_req(), MockToolbox()).trip.days[0]
    lunch = next(i for i, s in enumerate(day.stops) if s.meal == "lunch")
    legs = [leg.minutes for leg in day.legs]
    prev_end = day.stops[lunch - 1].end
    legs[lunch - 1] = 14 * 60 + 40 - (prev_end.hour * 60 + prev_end.minute)

    class Exact:
        def confirm(self, a, b, mode, date, at):
            i = next(j for j, s in enumerate(day.stops) if s.place.id == b.id)
            return legs[i - 1]

    got, stage = confirm.confirm_day(day, Exact())
    assert stage == 2
    after = [i for i in range(lunch + 1, len(day.stops)) if not day.stops[i].fixed]
    stays = [(s.end.hour * 60 + s.end.minute) - (s.start.hour * 60 + s.start.minute) for s in day.stops]
    new = [(s.end.hour * 60 + s.end.minute) - (s.start.hour * 60 + s.start.minute) for s in got.stops]
    assert all(new[i] == stays[i] for i in after)


def test_squeeze_shortens_only_sights():
    from app.agent import replan as rp
    trip = graph.run_planning(plan_req(), MockToolbox()).trip
    stops = trip.days[0].stops
    sight = next(s for s in stops if not s.meal and not s.fixed and (s.end.hour - s.start.hour) >= 1)
    meal = next(s for s in stops if s.meal)
    assert rp._stay(sight, squeeze=True) == rp.SQUEEZE_STAY
    assert rp._stay(meal, squeeze=True) == rp._stay(meal)


def test_ladder_never_returns_zero_options():
    # 어떤 상황이든: 비·늦음·웨이팅·피곤·문 닫음 x 하루 여러 시각
    trip = graph.run_planning(plan_req(), MockToolbox()).trip
    stops = trip.days[0].stops
    for kind in ("rain", "delay", "waiting", "tired", "closed"):
        for s in stops[1:]:
            at = dt.datetime.combine(DAY, s.start) - dt.timedelta(minutes=5)
            ev = t.TripEvent(type=kind, at=at, location=A, minutes=90, place_id=s.place.id)
            out = entry.replan(t.ReplanIn(trip=trip, event=ev), RealToolbox(None, None, book=RouteBook(None)))
            assert out.options or out.status == "no_change", (kind, s.place.name)
            assert not (out.options and out.status == "no_change")


def test_plan_day_that_cannot_be_fixed_is_flagged():
    # 모든 구간이 5시간이면 어떤 순서로도 못 맞춘다 -> 그날에 위반 표시
    tools = RealToolbox(None, None, book=RouteBook(FakeKakao(extra=300)))
    out = entry.plan_trip(plan_req(), tools)
    assert tools.book.stages == [4]
    flags = [v for v in out.violations if v.message == confirm.UNFIXED_MESSAGE]
    assert len(flags) == 1 and flags[0].severity == "error" and flags[0].date == DAY


def test_option_that_drops_a_meal_says_so():
    from app.agent import replan as rp
    trip = graph.run_planning(plan_req(), MockToolbox()).trip
    req = t.ReplanIn(trip=trip, event=t.TripEvent(type="tired", at=dt.datetime.combine(DAY, dt.time(9)), location=A))
    sit = rp.situation(req, MockToolbox())
    meal = next(s.meal for s in sit.todo if s.meal)
    without = sit.day.model_copy(update={"stops": [s for s in sit.day.stops if s.meal != meal]})
    assert rp.skipped_meals(sit, without) == f"{rp.MEAL_NAME[meal]} 건너뛰고 "
    assert rp.skipped_meals(sit, sit.day) == ""


def test_ledger_counts_only_sent_requests_and_keeps_why(tmp_path):
    class Sent(FakeKakao):
        def __init__(self, sent):
            super().__init__(fail=True)
            self.sent, self.do_send, self.reasons, self.last_error = 0, sent, {}, None

        def minutes(self, a, b, date, at):
            self.sent += self.do_send
            self.last_error = "길 못 찾음 (코드 102)"
            return super().minutes(a, b, date, at)

    budget = Budget(tmp_path / "b.json", env="eval", dev_cap=10)
    RouteBook(Sent(sent=0), budget=budget).confirm(A, B, "car", DAY, dt.time(10))
    assert budget.used()["total"] == 0
    book = RouteBook(Sent(sent=1), budget=budget)
    book.confirm(A, B, "car", DAY, dt.time(10))
    assert budget.used()["total"] == 1 and book.reasons == {"길 못 찾음 (코드 102)": 1}
    late = RouteBook(FakeKakao(), seconds=-1)
    late.confirm(A, B, "car", DAY, dt.time(10))
    assert late.reasons == {"요청당 확인 시간 넘김": 1}


def test_kakao_failure_kinds_without_values():
    import httpx

    from app.tools.kakao import KakaoDirections

    def answer(body, status=200):
        return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)))

    k = KakaoDirections("x", answer({"code": -10, "msg": "API limit has been exceeded."}, 400))
    assert k.seconds(A, B, DAY, dt.time(10)) is None and k.last_error == "한도 초과" and k.sent == 1
    k = KakaoDirections("x", answer({"routes": [{"result_code": 102}]}))
    assert k.seconds(A, B, DAY, dt.time(10)) is None and k.reasons == {"길 못 찾음 (코드 102)": 1}

    def slow(r):
        raise httpx.ReadTimeout("느림")

    k = KakaoDirections("x", httpx.Client(transport=httpx.MockTransport(slow)))
    assert k.seconds(A, B, DAY, dt.time(10)) is None and k.last_error == "시간 초과"
