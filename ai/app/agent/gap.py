# 빈틈 채우기: 다음 일정까지 남은 시간 안에 다녀올 수 있는 곳 추천

import datetime as dt

from app.agent.kinds import is_meal, new_pick_ok
from app.agent.rain import RAIN_ORDER, rain_warning
from app.agent.search import is_open, warnings_for
from app.schemas import tools as t
from app.tools.mock import MockToolbox, stay_minutes

BUFFER_MINUTES = 5
MIN_STAY = 15
# 식당 웨이팅 중에 다른 식당을 추천하지 않는다
# 영업시간을 모르는 곳은 빼지 않고 이만큼 점수를 깎는다
UNKNOWN_HOURS_PENALTY = 3


def _minutes_between(a: dt.datetime, b: dt.datetime) -> int:
    return int((b - a).total_seconds() // 60)


def fill_gap(req: t.FillGapIn, tools: MockToolbox) -> t.FillGapOut:
    available = _minutes_between(req.now, req.until)
    raining = req.now.hour in tools.rainy_hours(req.location, req.now.date())
    next_place = req.next_stop.place if req.next_stop else None
    exclude = set(req.exclude_ids) | ({next_place.id} if next_place else set())

    scored = []
    for place in tools.all_places():
        if place.id in exclude or is_meal(place) or not new_pick_ok(place):
            continue
        if raining and place.indoor == "outdoor":
            continue

        go = tools.travel_minutes(req.location, place, req.mode)
        back = tools.travel_minutes(place, next_place, req.mode) if next_place else 0
        stay = min(stay_minutes(place), available - go - back - BUFFER_MINUTES)
        if stay < MIN_STAY:
            continue

        arrive = req.now + dt.timedelta(minutes=go)
        leave = arrive + dt.timedelta(minutes=stay)
        opened = [is_open(place, arrive), is_open(place, leave)]
        if False in opened:
            continue
        unknown = None in opened

        match = sum(1 for p in req.preferences if p in " ".join([*place.tags, place.name]))
        # 비 오면 실내 > 반반 > 모름 순
        rain_score = 2 - RAIN_ORDER[place.indoor] * 2 if raining else 0
        score = match * 3 + rain_score - go / 10 - (UNKNOWN_HOURS_PENALTY if unknown else 0)
        slack = available - go - stay - back
        scored.append((score, place, go, stay, slack))

    scored.sort(key=lambda s: s[0], reverse=True)
    suggestions = []
    for _, place, go, stay, slack in scored[:3]:
        where = "바로 근처" if go <= 1 else f"{go}분 거리"
        reason = f"{where}, {stay}분 머물러도 다음 일정까지 {slack}분 여유"
        if raining and place.indoor == "indoor":
            reason += ", 실내라 비 걱정 없음"
        elif raining and place.indoor == "mixed":
            reason += ", 실내 공간 있음"
        warnings = warnings_for(place)
        if raining and (warning := rain_warning(place.indoor)):
            warnings.append(warning)
        suggestions.append(t.GapSuggestion(place=place, travel_minutes=go, stay_minutes=stay,
                                           reason=reason, warnings=warnings))
    return t.FillGapOut(suggestions=suggestions)
