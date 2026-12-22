"""AI 가 정한 방문 순서 그대로 시각 붙이기.

순서는 바꾸지 않는다. 이동시간·영업시간·점심 시간대만 맞추고, 안 되는 장소는 이유와 함께 돌려준다.
(백엔드 optimize-route 의 순서 유지 옵션이 생기면 그걸 부르게 바꾼다)
"""

import datetime as dt

from app.agent.kinds import is_meal
from app.hours.calendar import closure_on, hours_on
from app.schemas import tools as t
from app.schemas.itinerary import Day, Leg, Place, Stop
from app.tools.mock import DAY_END, MockToolbox, stay_minutes

# 식당은 이 시간 안에 도착해야 점심·저녁으로 친다. 일찍 오면 시작까지 기다린다
LUNCH_FROM = dt.time(11, 30)
LUNCH_TO = dt.time(13, 30)
DINNER_FROM = dt.time(17, 30)
DINNER_TO = dt.time(19, 30)


def _m(time: dt.time) -> int:
    return time.hour * 60 + time.minute


def _t(minutes: int) -> dt.time:
    minutes = min(minutes, 23 * 60 + 59)
    return dt.time(minutes // 60, minutes % 60)


def arrange_in_order(tools: MockToolbox, date: dt.date, start_at: dt.time, places: list[Place],
                     start_point: t.LatLng | None = None, mode: t.TravelMode = "car",
                     lunch: bool = True, dinner: bool = False, end_at: dt.time | None = None,
                     ) -> tuple[Day, list[tuple[Place, str]]]:
    """(하루 일정, [(못 넣은 장소, 이유)]).

    식당은 도착 시각으로 점심·저녁을 정한다. 점심 시간 안이면 점심, 지났으면 저녁(dinner=True 일 때)."""
    day_end = min(_m(DAY_END), _m(end_at)) if end_at else _m(DAY_END)
    meals: set[str] = set()
    stops: list[Stop] = []
    legs: list[Leg] = []
    skipped: list[tuple[Place, str]] = []
    pos: Place | t.LatLng | None = start_point
    now = _m(start_at)

    for p in places:
        travel = tools.travel_minutes(pos, p, mode, date, _t(now)) if pos is not None else 0
        start = now + travel
        today = hours_on(p.hours, date)
        if closure_on(p.closed_weekdays, p.other_closures, date) or today is False:
            skipped.append((p, "이날 쉼"))
            continue
        if today and start < _m(today.open):
            start = _m(today.open)
        # 브레이크타임에 도착하면 끝날 때까지 기다린다 (문 열기 전과 같게)
        if today and (pause := today.break_at(_t(start), _t(start))):
            start = _m(pause.end)
        meal = None
        if "dinner" in meals:
            skipped.append((p, "저녁 뒤에는 일정을 넣지 않음"))
            continue
        if is_meal(p):
            if lunch and "lunch" not in meals and start <= _m(LUNCH_TO):
                meal, start = "lunch", max(start, _m(LUNCH_FROM))
            # 점심을 아직 못 먹었는데 늦게 온 식당을 저녁으로 돌리면 몇 시간을 기다린다. 점심 뒤에만 저녁
            elif dinner and (not lunch or "lunch" in meals) and "dinner" not in meals \
                    and start <= _m(DINNER_TO):
                meal, start = "dinner", max(start, _m(DINNER_FROM))
            elif dinner and (not lunch or "lunch" in meals):
                skipped.append((p, f"저녁 시간({DINNER_FROM:%H:%M}~{DINNER_TO:%H:%M})이 지나서 도착 ({_t(start):%H:%M})"))
                continue
            else:
                skipped.append((p, f"점심 시간({LUNCH_FROM:%H:%M}~{LUNCH_TO:%H:%M})이 지나서 도착 ({_t(start):%H:%M})"))
                continue
        end = start + stay_minutes(p)
        if today and today.too_late(_t(start)):
            skipped.append((p, f"입장 마감 {today.last_entry:%H:%M} 지나서 도착 ({_t(start):%H:%M})"))
            continue
        if today and not today.contains(_t(start), _t(end)):
            pause = today.break_at(_t(start), _t(end))
            why = f"브레이크타임 {pause.start:%H:%M}~{pause.end:%H:%M}에 걸림" if pause else "영업시간 안에 못 들름"
            skipped.append((p, f"{why} (도착 {_t(start):%H:%M})"))
            continue
        if end > day_end:
            skipped.append((p, f"이날 일정 시간({_t(day_end):%H:%M}까지) 안에 못 끝남"))
            continue
        if stops:
            legs.append(Leg(mode=mode, minutes=travel))
        stops.append(Stop(id=p.id, place=p, start=_t(start), end=_t(end), cost=p.fee or 0, meal=meal))
        if meal:
            meals.add(meal)
        pos, now = p, end

    return Day(date=date, stops=stops, legs=legs), skipped
