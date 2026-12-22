"""고칠 기회를 다 쓰고도 비 오는 시간에 실외가 남으면, 그 자리를 근처 실내로 바꾼다.

LLM 을 다시 부르지 않는다. 바꾸면 뒤 시각이 밀려 다른 곳이 비에 걸릴 수 있어서
바꾼 하루를 다시 검사하고, 그날 오류가 줄지 않으면 다음 후보로. 바꿀 곳이 없으면 그 장소를 뺀다.
"""

import datetime as dt

from app.agent.kinds import is_meal, new_pick_ok
from app.agent.order import arrange_in_order
from app.agent.validator import check_day
from app.agent.window import day_window
from app.schemas import tools as t
from app.schemas.itinerary import Day, Place, Trip, Violation
from app.tools.mock import MockToolbox, haversine_km

# 바꿀 실내 후보: 원래 장소에서 이 거리 안, 가까운 순 몇 곳까지 시험
SWAP_KM = 10
SWAP_TRIES = 5


def _errors(day: Day, rainy: set[int], mode) -> list[Violation]:
    return [v for v in check_day(day, rainy, mode) if v.severity == "error"]


def _point(p: Place) -> t.LatLng:
    return t.LatLng(lat=p.lat, lng=p.lng)


def _indoor_near(bad: Place, places: tuple[Place, ...], used_ids: set[str], used_names: set[str]) -> list[Place]:
    near = [
        p for p in places
        if p.indoor == "indoor" and not is_meal(p) and new_pick_ok(p)
        and p.id not in used_ids and p.name.replace(" ", "") not in used_names
        and haversine_km(_point(bad), _point(p)) <= SWAP_KM
    ]
    near.sort(key=lambda p: haversine_km(_point(bad), _point(p)))
    return near[:SWAP_TRIES]


def _arrange(day: Day, order: list[Place], req: t.TripRequest, tools: MockToolbox) -> tuple[Day, bool]:
    """그 순서대로 시각을 다시 붙인 하루, 다 들어갔는지"""
    win = day_window(req, day.date)
    new, skipped = arrange_in_order(tools, day.date, win.start, order, req.start_point, req.mode,
                                    lunch=win.lunch, dinner=win.dinner, end_at=win.end)
    return new.model_copy(update={"start_at": day.start_at, "end_at": day.end_at}), not skipped


def swap_rain(trip: Trip, rainy_by_date: dict[dt.date, set[int]], req: t.TripRequest,
              tools: MockToolbox, places: tuple[Place, ...]) -> Trip:
    used_ids = {s.place.id for d in trip.days for s in d.stops}
    used_names = {s.place.name.replace(" ", "") for d in trip.days for s in d.stops}
    days = []
    for day in trip.days:
        rainy = rainy_by_date.get(day.date) or set()
        errors = _errors(day, rainy, trip.mode)
        if not any(v.type == "rain_outdoor" for v in errors):
            days.append(day)
            continue
        while bad_id := next((v.stop_id for v in errors if v.type == "rain_outdoor"), None):
            order = [s.place for s in day.stops]
            i = next(k for k, p in enumerate(order) if p.id == bad_id)
            tries = [order[:i] + [c] + order[i + 1:] for c in _indoor_near(order[i], places, used_ids, used_names)]
            tries.append(order[:i] + order[i + 1:])  # 마지막은 빼기
            for cand in tries:
                new, ok = _arrange(day, cand, req, tools)
                new_errors = _errors(new, rainy, trip.mode)
                if ok and len(new_errors) < len(errors):
                    break
            else:
                break  # 바꿔도 빼도 줄지 않으면 그대로 둔다
            added = {s.place.id for s in new.stops} - {s.place.id for s in day.stops}
            used_ids |= added
            used_names |= {s.place.name.replace(" ", "") for s in new.stops if s.place.id in added}
            day, errors = new, new_errors
        days.append(day)
    return trip.model_copy(update={"days": days})
