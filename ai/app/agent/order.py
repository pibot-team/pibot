"""AI 가 정한 방문 순서 그대로 시각 붙이기.

순서는 바꾸지 않는다. 이동시간·영업시간·점심 시간대만 맞추고, 안 되는 장소는 이유와 함께 돌려준다.
(백엔드 optimize-route 의 순서 유지 옵션이 생기면 그걸 부르게 바꾼다)
"""

import datetime as dt

from app.hours.calendar import closure_on, hours_on
from app.schemas import tools as t
from app.schemas.itinerary import Day, Leg, Place, Stop
from app.tools.mock import DAY_END, MockToolbox, stay_minutes

# 식당은 이 시간 안에 도착해야 점심으로 친다. 일찍 오면 시작까지 기다린다
LUNCH_FROM = dt.time(11, 30)
LUNCH_TO = dt.time(13, 30)
MEAL_CATEGORIES = {"음식점"}


def _m(time: dt.time) -> int:
    return time.hour * 60 + time.minute


def _t(minutes: int) -> dt.time:
    minutes = min(minutes, 23 * 60 + 59)
    return dt.time(minutes // 60, minutes % 60)


def arrange_in_order(tools: MockToolbox, date: dt.date, start_at: dt.time, places: list[Place],
                     start_point: t.LatLng | None = None, mode: t.TravelMode = "car",
                     ) -> tuple[Day, list[tuple[Place, str]]]:
    """(하루 일정, [(못 넣은 장소, 이유)])."""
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
        if p.category in MEAL_CATEGORIES:
            if start > _m(LUNCH_TO):
                skipped.append((p, f"점심 시간({LUNCH_FROM:%H:%M}~{LUNCH_TO:%H:%M})이 지나서 도착 ({_t(start):%H:%M})"))
                continue
            start = max(start, _m(LUNCH_FROM))
        end = start + stay_minutes(p)
        if today and today.last_entry and start > _m(today.last_entry):
            skipped.append((p, f"입장 마감 {today.last_entry:%H:%M} 지나서 도착 ({_t(start):%H:%M})"))
            continue
        if end > _m(DAY_END) or (today and not today.contains(_t(start), _t(end))):
            skipped.append((p, f"영업시간 안에 못 들름 (도착 {_t(start):%H:%M})"))
            continue
        if stops:
            legs.append(Leg(mode=mode, minutes=travel))
        stops.append(Stop(id=p.id, place=p, start=_t(start), end=_t(end), cost=p.fee or 0))
        pos, now = p, end

    return Day(date=date, stops=stops, legs=legs), skipped
