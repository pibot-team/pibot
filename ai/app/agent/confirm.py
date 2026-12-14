"""최종 일정을 카카오 실제 이동시간으로 확인하고, 어긋나면 고친다.

일정은 보수적 어림 이동시간(app/tools/routes.py)으로 짜고 검사한다. 여기서는 최종 일정의 구간만 카카오에 묻고
1. 실제값으로 시각만 다시 붙인다. 여유로 흡수되면 그대로 확정
2. 영업시간·식사 시간·예약에 걸리면 최소 조정: 머무는 시간 줄이기, 앞 일정을 당길 수 있는 만큼 당기기
3. 그래도 안 되면 부르는 쪽이 이번 요청 안에서 실제값을 고정한 채 그날 일정을 다시 짠다 (여기선 None)
"""

import datetime as dt
import itertools

from app.agent.kinds import is_meal
from app.agent.order import DINNER_FROM, LUNCH_FROM, arrange_in_order
from app.agent.validator import DINNER_TO as MEAL_DINNER_TO
from app.agent.validator import LUNCH_TO as MEAL_LUNCH_TO
from app.agent.validator import check_day
from app.hours.calendar import hours_on
from app.schemas import tools as t
from app.schemas.itinerary import Day, Leg, Violation

# 2단계에서 머무는 시간을 줄이는 한도 (원래의 75% 까지, 30분 밑으로는 안 줄임)
SHRINK = 0.75
UNFIXED_MESSAGE = "실제 이동시간으로 확인했더니 이날 일정이 맞지 않는데 고치지 못함. 출발 전에 시간을 다시 확인해 주세요"
MIN_STAY = 30
# 3단계에서 순서를 다 해보는 장소 수 상한
MAX_PERMUTE = 6


def _m(time: dt.time) -> int:
    return time.hour * 60 + time.minute


def _t(minutes: int) -> dt.time:
    minutes = min(minutes, 23 * 60 + 59)
    return dt.time(minutes // 60, minutes % 60)


def ask_legs(day: Day, book, mode: str, first: int = 0, origin: t.LatLng | None = None) -> list[int | None]:
    """first 번째 일정부터 들어가는 구간을 카카오에 묻는다. 반환은 day.legs 와 같은 자리(i-1 = i 로 가는 구간).
    first 번째로 가는 구간은 origin(지금 있는 곳)이 있으면 거기서."""
    out: list[int | None] = [None] * max(0, len(day.stops) - 1)
    for i in range(max(1, first), len(day.stops)):
        frm = origin if (origin is not None and i == first) else day.stops[i - 1].place
        dep = day.stops[i - 1].end
        out[i - 1] = book.confirm(frm, day.stops[i].place, mode, day.date, dep)
    return out


class Broken(str):
    """retime 이 실패한 이유. idx = 걸린 일정 자리."""

    idx: int = 0


def _broken(msg: str, idx: int) -> Broken:
    out = Broken(msg)
    out.idx = idx
    return out


def retime(day: Day, legs: list[int | None], first: int = 0, pull_upto: int | None = None,
           shrink: frozenset[int] = frozenset(), now: int | None = None) -> Day | Broken:
    """같은 순서로 시각을 다시 붙인다. first 앞 일정은 그대로. 기본은 원래 시각보다 일찍 시작하지 않는다 (밀리기만).
    2단계 최소 조정: pull_upto 자리까지는 영업 시작·식사 시간 시작까지 당길 수 있고, shrink 자리는 머무는 시간을 줄인다.
    안 되면 Broken (이유와 자리)."""
    stops = list(day.stops[:first])
    new_legs = list(day.legs[: max(0, first - 1)])
    for i in range(first, len(day.stops)):
        s = day.stops[i]
        stay = _m(s.end) - _m(s.start)
        leg = 0
        if i >= 1:
            leg = legs[i - 1] if legs[i - 1] is not None else day.legs[i - 1].minutes
        if i == 0:
            arrive = _m(s.start)
        else:
            base = _m(stops[-1].end) if stops else now
            if now is not None and i == first:
                base = max(base, now)
            arrive = base + leg
        # 지금 바로 다음 일정은 당기지 않는다 (늦음처럼 출발이 밀린 상황을 여기선 모름)
        if pull_upto is not None and i <= pull_upto and not (now is not None and i == first):
            floor = _m(day.start_at) if day.start_at else 0
            today = hours_on(s.place.hours, day.date)
            if today:
                floor = max(floor, _m(today.open))
            if s.meal == "lunch":
                floor = max(floor, _m(LUNCH_FROM))
            elif s.meal == "dinner":
                floor = max(floor, _m(DINNER_FROM))
            start = max(arrive, floor)
        else:
            start = max(arrive, _m(s.start))
        if i in shrink and not s.fixed and not is_meal(s.place) and stay > MIN_STAY:
            stay = max(MIN_STAY, round(stay * SHRINK))
        if s.fixed:
            if arrive > _m(s.start):
                return _broken(f"{s.place.name} 예약 시각({s.start:%H:%M})에 못 감", i)
            start = _m(s.start)
        # 식사는 검사기와 같은 시간대까지 (원래 그보다 늦게 잡혀 있었으면 원래 시각까지)
        if s.meal == "lunch" and start > max(_m(MEAL_LUNCH_TO), _m(s.start)):
            return _broken(f"{s.place.name} 점심 시간 지나서 도착", i)
        if s.meal == "dinner" and start > max(_m(MEAL_DINNER_TO), _m(s.start)):
            return _broken(f"{s.place.name} 저녁 시간 지나서 도착", i)
        if i >= 1:
            new_legs.append(Leg(mode=day.legs[i - 1].mode, minutes=leg))
        stops.append(s.model_copy(update={"start": _t(start), "end": _t(start + stay)}))
    return day.model_copy(update={"stops": stops, "legs": new_legs})


def errors(day: Day, rainy: set[int] | None, mode: str, first: int = 0) -> list[Violation]:
    done = {s.id for s in day.stops[:first]}
    return [v for v in check_day(day, rainy, mode) if v.severity == "error" and v.stop_id not in done]


def confirm_day(day: Day, book, mode: str = "car", rainy: set[int] | None = None, first: int = 0,
                origin: t.LatLng | None = None, now: int | None = None,
                bad=None) -> tuple[Day | None, int]:
    """(확인된 하루, 몇 단계에서 됐는지). 1·2 단계로 안 되면 (None, 3).
    bad(day) -> 문제 있는 stop_id 목록. 없으면 일정 검사기 오류 (재계획은 비·예약 규칙이 달라서 따로 넘긴다)."""
    if len(day.stops) <= first:
        return day, 1
    if bad is None:
        def bad(d):
            return [v.stop_id for v in errors(d, rainy, mode, first)]
    legs = ask_legs(day, book, mode, first, origin)

    def where_broken(got) -> int | None:
        if isinstance(got, Broken):
            return got.idx
        ids = bad(got)
        if not ids:
            return None
        pos = {s.id: i for i, s in enumerate(got.stops)}
        return min((pos[i] for i in ids if i in pos), default=len(got.stops) - 1)

    got = retime(day, legs, first, now=now)
    k = where_broken(got)
    if k is None:
        return got, 1
    # 2단계 최소 조정: 걸린 곳까지만 당기기 -> 걸린 곳 앞만 머무는 시간 줄이기 -> 그래도 안 되면 남은 곳 전부
    ahead = frozenset(range(first, k))
    rest = frozenset(range(first, len(day.stops)))
    for pull, shrink in ((k, frozenset()), (k, ahead), (len(day.stops), rest)):
        got = retime(day, legs, first, pull, shrink, now)
        if where_broken(got) is None:
            return got, 2
    return None, 3


def replan_day(tools, req: t.TripRequest, day: Day, rainy: set[int] | None, win) -> Day | None:
    """3단계 (일정 짜기): 확인한 실제값을 고정한 채 그날 장소로 순서를 다시 짠다. 새로 생긴 구간도 다시 확인."""
    places = [s.place for s in day.stops]
    orders = itertools.permutations(places) if len(places) <= MAX_PERMUTE else [places]
    best = None
    for order in orders:
        got, skipped = arrange_in_order(tools, day.date, win.start, list(order), req.start_point, req.mode,
                                        lunch=win.lunch, dinner=win.dinner, end_at=win.end)
        if skipped or errors(got, rainy, req.mode):
            continue
        total = sum(leg.minutes for leg in got.legs)
        if best is None or total < best[0]:
            best = (total, got)
    if best is None:
        return None
    got = best[1].model_copy(update={"start_at": day.start_at, "end_at": day.end_at})
    confirmed, stage = confirm_day(got, tools.book, req.mode, rainy)
    return confirmed if stage < 3 else None


def with_real_legs(day: Day, book, mode: str) -> Day:
    """못 고친 날: 시각은 그대로 두고 이동만 실제값으로 바꿔서 검사기가 문제를 보이게 한다."""
    legs = [Leg(mode=leg.mode, minutes=book.travel_minutes(a.place, b.place, mode))
            for leg, a, b in zip(day.legs, day.stops, day.stops[1:])]
    return day.model_copy(update={"legs": legs})


def numbers(day: Day, now: int, first: int) -> tuple[int, int]:
    """(남은 이동 합계, 남은 빈 시간 합계). first 번째 일정부터."""
    move = free = 0
    prev = now
    for i in range(first, len(day.stops)):
        s = day.stops[i]
        leg = day.legs[i - 1].minutes if 0 < i <= len(day.legs) else 0
        move += leg
        free += max(0, _m(s.start) - prev - leg)
        prev = _m(s.end)
    return move, free



def confirm_trip(req: t.TripRequest, trip, tools) -> t.PlanTripOut:
    """일정 짜기 결과의 모든 날을 확인한다. tools 에 book 이 없으면(가짜 도구) 그대로."""
    from app.agent.graph import _center
    from app.agent.validator import check_trip
    from app.agent.window import day_window

    book = getattr(tools, "book", None)
    rainy = {d.date: tools.rainy_hours(_center([s.place for s in d.stops]), d.date) for d in trip.days if d.stops}
    if book is None:
        return t.PlanTripOut(trip=trip, violations=check_trip(trip, rainy))
    days, unfixed = [], []
    for day in trip.days:
        got, stage = confirm_day(day, book, req.mode, rainy.get(day.date))
        if got is None:
            got = replan_day(tools, req, day, rainy.get(day.date), day_window(req, day.date))
        if got is None:
            stage = 4
            got = with_real_legs(day, book, req.mode)
            # 못 고친 날은 조용히 내보내지 않는다: 검사기 결과와 별도로 그날 전체에 표시
            unfixed.append(Violation(type="travel_time", date=day.date, message=UNFIXED_MESSAGE))
        book.stages.append(stage)
        days.append(got)
    trip = trip.model_copy(update={"days": days})
    return t.PlanTripOut(trip=trip, violations=unfixed + check_trip(trip, rainy))


def confirm_options(req: t.ReplanIn, out: t.ReplanOut, tools, again=None, limit: int = 3) -> t.ReplanOut:
    """재계획 선택지마다 남은 구간을 확인한다. 1·2 단계로 안 되는 선택지는 빼고, again(실제값을 고정한 채
    선택지를 다시 만드는 함수)으로 한 번 더 만들어 확인한다. 깨진 선택지는 내지 않는다."""
    book = getattr(tools, "book", None)
    if book is None or not out.options:
        return out
    date = req.event.at.date()
    idx = next(i for i, d in enumerate(req.trip.days) if d.date == date)
    now = _m(req.event.at.time())
    first = sum(_m(s.start) < now for s in req.trip.days[idx].stops)
    mode = req.trip.mode
    good: list[t.ReplanOption] = []
    seen: set[tuple] = set()
    from app.agent import replan as rp

    sit = rp.situation(req, tools)
    old_ids = {s.place.id for s in req.trip.days[idx].stops}

    def bad(day):
        # 재계획 검사 (쪽마다 비, 지난 일정·예약 자체 문제는 뺌) + 새로 넣은 곳으로 가는 이동 상한 (실제값으로)
        ids = [v.stop_id for v in rp.errors(sit, day)]
        ids += [s.id for j, s in enumerate(day.stops) if j >= max(1, first) and s.place.id not in old_ids
                and day.legs[j - 1].minutes > sit.max_move]
        return ids

    def check_all(options, again_round: bool = False) -> int:
        broken = 0
        for o in options:
            day = o.trip.days[idx]
            got, stage = confirm_day(day, book, mode, None, first, req.event.location, now, bad)
            book.stages.append(4 if got is None else 3 if again_round else stage)
            if got is None:
                broken += 1
                continue
            key = tuple((s.place.id, s.start) for s in got.stops)
            if key in seen or len(good) >= limit:
                continue
            seen.add(key)
            days = list(o.trip.days)
            days[idx] = got
            move, free = numbers(got, now, first)
            label = o.label.split(" (이동")[0] + f" (이동 {move}분, 여유 {free}분)"
            good.append(o.model_copy(update={"label": label, "trip": o.trip.model_copy(update={"days": days}),
                                             "violations": rp.check(sit, got)}))
        return broken

    if check_all(out.options) and again is not None and len(good) < limit:
        # 3단계: 확인한 실제값이 book 에 남아 있어서, 다시 만들면 그 구간은 실제값으로 짠다
        check_all(again().options, again_round=True)
    return t.ReplanOut(options=good)
