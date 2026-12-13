"""여행 중 재계획: 비 (#9). 늦음·웨이팅·피곤·문 닫음은 events.py 가 같은 도구를 쓴다.

남은 일정을 다시 짠 선택지 2~3개를 만든다.
- 시간 배치·영업시간·검사는 코드 도구가 한다 (순서 바꾸기, 장소 바꾸기, 장소 찾기)
- LLM 은 도구를 골라 부르면서 어떤 장소로 바꿀지, 선택지 문구를 정한다
- 키가 없거나 LLM 이 실패하면 같은 도구를 규칙대로 부른다
- 이미 시작한 일정과 예약(fixed) 일정은 바꾸지 않는다. 검사 오류가 있는 선택지는 버린다
"""

import dataclasses
import datetime as dt
import itertools
import json
import logging
import math
import time
from dataclasses import dataclass, field

from app.agent.kinds import is_meal, kind, on_chuja
from app.agent.order import DINNER_FROM as DINNER_AT
from app.agent.rain import rain_warning
from app.agent.validator import DINNER_FROM, DINNER_TO, LUNCH_FROM, LUNCH_TO, check_day
from app.config import settings
from app.hours.calendar import closure_on, hours_on
from app.schemas import tools as t
from app.schemas.itinerary import Day, Leg, Place, Stop, Trip, Violation
from app.tools.mock import (
    DAY_END,
    PARKING_MINUTES,
    ROAD_FACTOR,
    SPEED_KMH,
    MockToolbox,
    haversine_km,
    side_of,
    stay_minutes,
)

log = logging.getLogger(__name__)

# 사용자가 "비 온다"고 알린 시각부터 이만큼은 비로 본다 (예보에 없어도)
REPORTED_RAIN_HOURS = 2
MAX_OPTIONS = 3
# 이보다 많으면 순서를 다 해보지 않는다
MAX_PERMUTE = 6
# 순서 후보 중 실제 이동시간으로 다시 보는 개수
REAL_ORDERS = 4
# 재계획 한 번에 길찾기에 쓰는 시간 상한(초). 넘으면 어림값으로 (카카오 한 번 시간 제한 3초가 더해질 수 있음)
REQUEST_BUDGET_SEC = 6
# 카카오가 이만큼 실패하면 (한도 초과 등) 남은 구간은 어림값으로
FAIL_LIMIT = 2
# 어림값에 얹는 여유. 저장해 둔 카카오 9,307구간에서 실제(주차 포함)/어림의 95%가 1.5배 안이었다
ROUGH_MARGIN = 1.5
# 빼는 안을 냈을 때 이보다 긴 빈 시간이 생기면 그대로는 안 내고 쉬는 곳을 끼운다(분)
LONG_GAP = 120
# 비 맞는 곳을 뺄 때 앞당겨져 새로 비 맞는 곳을 더 빼 보는 횟수
DROP_ROUNDS = 3
NEARBY_LIMIT = 8
# "근처"로 찾을 때 이 거리 안에서만
NEAR_KM = 15
# 바꾼 장소로 가는 이동 한 번의 상한. 비 피하려고 섬 반대쪽까지 1시간 넘게 가는 선택지는 안 낸다
MAX_MOVE_MINUTES = 40
# "너무 멀어" 하면
CLOSER_MOVE_MINUTES = 20
# 사람이 읽는 이름
KIND_NAME = {"카페": "카페", "문화시설": "박물관·전시", "레포츠": "체험", "쇼핑": "쇼핑", "관광지": "관광지"}
# 바꿀 후보 순서. 볼거리 먼저, 가게는 뒤로
CATEGORY_RANK = {"관광지": 0, "문화시설": 0, "레포츠": 1, "쇼핑": 2}
# 여행 일정에 넣을 곳이 아님 (야영장, 반려동물 시설)
SKIP_TAGS = {"캠핑", "야영장", "반려동물병원", "애견미용실", "애견호텔", "애견유치원"}
# 비 올 때 가기 좋은 곳 (TourAPI·비짓제주 태그)
RAIN_TAGS = {"실내관광지", "비.눈", "박물관", "미술/박물관", "미술관", "전시", "실내"}
MAX_TURNS = 8
SIDE_NAME = {"west": "서쪽", "east": "동쪽"}


def _m(time: dt.time) -> int:
    return time.hour * 60 + time.minute


def _t(minutes: int) -> dt.time:
    minutes = min(minutes, 23 * 60 + 59)
    return dt.time(minutes // 60, minutes % 60)


def _point(p: Place) -> t.LatLng:
    return t.LatLng(lat=p.lat, lng=p.lng)


# ---------------------------------------------------------------- 상황

@dataclass
class Situation:
    trip: Trip
    day_index: int
    now: int  # 분
    origin: t.LatLng
    # 이미 시작했거나 지난 일정 (안 바꿈)
    done: list[Stop]
    # 남은 일정. fixed 는 시각 그대로
    todo: list[Stop]
    # 쪽(west/east)마다 비 오는 시각
    rainy: dict[str, set[int]]
    # 지금 있는 실외 일정을 비 때문에 일찍 끝냈는지
    cut: Stop | None = None
    # 선택지를 보고 다시 짜 달라고 한 것
    wish: t.ReplanWish | None = None
    # 지금 일정을 일찍 끝내서 앞당겨지면 비 시간에 들어가는 일정
    pulled_into_rain: set[str] = field(default_factory=set)

    @property
    def avoid(self) -> set[str]:
        return set(self.wish.avoid_place_ids) if self.wish else set()

    @property
    def max_move(self) -> int:
        return CLOSER_MOVE_MINUTES if self.wish and self.wish.closer else MAX_MOVE_MINUTES

    @property
    def day(self) -> Day:
        return self.trip.days[self.day_index]

    @property
    def movable(self) -> list[Stop]:
        return [s for s in self.todo if not s.fixed]

    def rainy_at(self, p: Place) -> set[int]:
        return self.rainy.get(side_of(_point(p)), set())


def situation(req: t.ReplanIn, tools: MockToolbox) -> Situation | None:
    date = req.event.at.date()
    idx = next((i for i, d in enumerate(req.trip.days) if d.date == date), None)
    if idx is None:
        return None
    day = req.trip.days[idx]
    now = _m(req.event.at.time())
    done = [s for s in day.stops if _m(s.start) < now]
    todo = [s for s in day.stops if _m(s.start) >= now]
    here = side_of(req.event.location)
    is_rain = req.event.type == "rain"
    reported = set(range(req.event.at.hour, req.event.at.hour + REPORTED_RAIN_HOURS)) if is_rain else set()
    rainy = {}
    for side, point in (("west", t.LatLng(lat=33.4, lng=126.3)), ("east", t.LatLng(lat=33.4, lng=126.8))):
        rainy[side] = set(tools.rainy_hours(point, date))
    rainy[here] = tools.rainy_hours(req.event.location, date) | reported
    # 실외에 있는데 지금 비가 오면 그 일정은 지금 끝낸다 (시작 시각·장소는 그대로)
    cut = None
    if done:
        cur = done[-1]
        if (is_rain and _m(cur.end) > now and not cur.fixed and cur.place.indoor == "outdoor"
                and req.event.at.hour in rainy.get(side_of(_point(cur.place)), set())):
            cut = cur.model_copy(update={"end": _t(now)})
            done[-1] = cut
    start = max([now] + [_m(s.end) for s in done])
    return Situation(req.trip, idx, start, req.event.location, done, todo, rainy, cut, req.wish)


# ---------------------------------------------------------------- 검사

def check(sit: Situation, day: Day) -> list[Violation]:
    """비는 장소가 있는 쪽 예보로 본다 (서쪽에 비, 동쪽은 맑음 같은 경우)."""
    out = [v for v in check_day(day, None, sit.trip.mode) if v.type != "rain_outdoor"]
    for stop in day.stops:
        if sit.cut and stop.id == sit.cut.id:
            continue  # 비 오기 시작한 지금 끝내므로 비는 안 맞는다
        rainy = sit.rainy_at(stop.place)
        hours = range(stop.start.hour, max(stop.end.hour, stop.start.hour + 1))
        if not any(h in rainy for h in hours):
            continue
        if stop.place.indoor == "outdoor":
            out.append(Violation(type="rain_outdoor", date=day.date, stop_id=stop.id,
                                 message=f"{stop.place.name}은(는) 실외인데 비 예보 시간대"))
        elif warning := rain_warning(stop.place.indoor):
            out.append(Violation(type="rain_outdoor", severity="warning", date=day.date,
                                 stop_id=stop.id, message=f"{stop.place.name} 비 예보: {warning}"))
    return out


def errors(sit: Situation, day: Day) -> list[Violation]:
    """바꿀 수 있는 일정의 오류만. 이미 시작한 일정과 예약 자체의 문제(휴무 등)는 재계획으로 못 고친다."""
    done = {s.id for s in sit.done}
    fixed = {s.id for s in sit.todo if s.fixed}
    return [v for v in check(sit, day) if v.severity == "error" and v.stop_id not in done
            and not (v.stop_id in fixed and v.type != "travel_time")]


def to_replace(sit: Situation) -> list[Stop]:
    """바꿔야 할 일정: 비 맞는 곳 + 빼 달라고 한 곳 (예약 제외)."""
    rain = rain_conflicts(sit)
    ids = {s.id for s in rain}
    return rain + [s for s in sit.todo if s.place.id in sit.avoid and not s.fixed and s.id not in ids]


def rain_conflicts(sit: Situation) -> list[Stop]:
    ids = {v.stop_id for v in errors(sit, sit.day) if v.type == "rain_outdoor"} | sit.pulled_into_rain
    return [s for s in sit.movable if s.id in ids]


def with_pulled(sit: Situation, tools: MockToolbox) -> Situation:
    """지금 일정을 일찍 끝내면 뒤 일정이 앞당겨진다. 그때 비 시간에 들어가는 실외 일정도 바꿀 대상."""
    if not sit.cut:
        return sit
    day = build(sit, tools, list(sit.movable))
    if isinstance(day, str):
        return sit
    ids = {v.stop_id for v in errors(sit, day) if v.type == "rain_outdoor"}
    return dataclasses.replace(sit, pulled_into_rain=ids)


class OneRequest:
    """재계획 한 번 동안 같은 구간은 출발 시각이 달라도 한 번만 묻는다.
    순서를 여러 개 맞춰 보면 같은 구간을 시각만 바꿔 계속 부르게 돼서 카카오 호출이 수백 번까지 늘었다.

    전체 시간 제한: 길찾기에 REQUEST_BUDGET_SEC 넘게 쓰거나 카카오가 FAIL_LIMIT 번 실패하면(한도 초과·느림)
    남은 구간은 직선거리 어림에 여유(ROUGH_MARGIN 배)를 얹은 값으로 검사한다. rough 가 True 면 어림값을 쓴 것."""

    def __init__(self, tools: MockToolbox, budget: float = REQUEST_BUDGET_SEC):
        self._tools = tools
        self._memo: dict[tuple, int] = {}
        self._budget = budget
        self._start = time.monotonic()
        self._fail0 = self._failures()
        self.rough = False

    def __getattr__(self, name):
        return getattr(self._tools, name)

    def _failures(self) -> int:
        return getattr(getattr(self._tools, "kakao", None), "failures", 0) or 0

    def travel_minutes(self, a, b, mode="car", date: dt.date | None = None, at: dt.time | None = None) -> int:
        key = (round(a.lat, 5), round(a.lng, 5), round(b.lat, 5), round(b.lng, 5), mode)
        if key in self._memo:
            return self._memo[key]
        if not self.rough and (time.monotonic() - self._start > self._budget
                               or self._failures() - self._fail0 >= FAIL_LIMIT):
            log.warning("재계획 길찾기 시간 초과·실패, 남은 구간은 어림값으로")
            self.rough = True
        if self.rough:
            km = haversine_km(t.LatLng(lat=a.lat, lng=a.lng), t.LatLng(lat=b.lat, lng=b.lng))
            self._memo[key] = math.ceil(_estimate_minutes(km, mode) * ROUGH_MARGIN)
        else:
            self._memo[key] = self._tools.travel_minutes(a, b, mode, date, at)
        return self._memo[key]


class _Rough:
    """길찾기 없이 직선거리로 어림하는 이동시간. 순서 후보를 거를 때만 쓴다."""

    def __init__(self, tools: MockToolbox):
        self._tools = tools

    def __getattr__(self, name):
        return getattr(self._tools, name)

    def travel_minutes(self, a, b, mode="car", date=None, at=None) -> int:
        return _estimate_minutes(haversine_km(t.LatLng(lat=a.lat, lng=a.lng), t.LatLng(lat=b.lat, lng=b.lng)), mode)


# ---------------------------------------------------------------- 배치

def _stay(item: Stop | Place) -> int:
    if isinstance(item, Stop):
        return _m(item.end) - _m(item.start)
    return stay_minutes(item)


def _place(item: Stop | Place) -> Place:
    return item.place if isinstance(item, Stop) else item


def _estimate_minutes(km: float, mode: str) -> int:
    return round(km * ROAD_FACTOR / SPEED_KMH[mode] * 60) + PARKING_MINUTES[mode]


def _meal(item: Stop | Place, had_lunch: bool, day: Day | None = None,
          roles: dict[str, str] | None = None) -> str | None:
    """점심·저녁 자리. 일정에 적힌 식사, 없으면 잡혀 있던 시각으로.
    새로 넣는 식당은 바꾼 일정의 식사를 물려받고, 그것도 없으면 점심이 아직 없고 점심이 들어가는 날이면 점심."""
    if not is_meal(_place(item)):
        return None
    if not isinstance(item, Stop):
        if roles and item.id in roles:
            return roles[item.id]
        lunch_day = not (day and day.start_at and day.start_at > dt.time(12, 30))
        return "lunch" if lunch_day and not had_lunch else "dinner"
    if item.meal:
        return item.meal
    if LUNCH_FROM <= item.start <= LUNCH_TO:
        return "lunch"
    if DINNER_FROM <= item.start <= DINNER_TO:
        return "dinner"
    return None


def build(sit: Situation, tools: MockToolbox, order: list[Stop | Place],
          roles: dict[str, str] | None = None) -> Day | str:
    """정한 순서대로 시각을 붙인다. 예약은 그 시각에, 점심은 점심 시간 안에 둔다. 안 되면 이유 문자열."""
    date = sit.day.date
    stops = list(sit.done)
    legs = list(sit.day.legs[: max(0, len(sit.done) - 1)])
    pos, now = sit.origin, sit.now
    fixed = sorted((s for s in sit.todo if s.fixed), key=lambda s: s.start)
    day_end = min(_m(DAY_END), _m(sit.day.end_at)) if sit.day.end_at else _m(DAY_END)

    def travel(p: Place) -> int:
        return tools.travel_minutes(pos, p, sit.trip.mode, date, _t(now))

    def add(stop: Stop, minutes: int):
        nonlocal pos, now
        if stops:
            legs.append(Leg(mode=sit.trip.mode, minutes=minutes))
        stops.append(stop)
        pos, now = _point(stop.place), _m(stop.end)

    def put_fixed() -> str | None:
        f = fixed.pop(0)
        minutes = travel(f.place)
        if now + minutes > _m(f.start):
            return f"{f.place.name} 예약 시각({f.start:%H:%M})에 못 감"
        add(f, minutes)
        return None

    for item in order:
        p = _place(item)
        if any(s.meal == "dinner" for s in stops):
            return f"저녁 뒤에 {p.name} 일정"
        while True:
            minutes = travel(p)
            start = now + minutes
            today = hours_on(p.hours, date)
            if closure_on(p.closed_weekdays, p.other_closures, date) or today is False:
                return f"{p.name} 이날 쉼"
            if today and start < _m(today.open):
                start = _m(today.open)
            meal = _meal(item, any(s.meal == "lunch" for s in stops), sit.day, roles)
            if meal == "lunch":
                if start > _m(LUNCH_TO):
                    return f"{p.name} 점심 시간({LUNCH_TO:%H:%M}까지) 지나서 도착"
                start = max(start, _m(LUNCH_FROM))
            elif meal == "dinner":
                if start > _m(DINNER_TO):
                    return f"{p.name} 저녁 시간({DINNER_TO:%H:%M}까지) 지나서 도착"
                start = max(start, _m(DINNER_AT))
            end = start + _stay(item)
            if fixed:
                back = tools.travel_minutes(p, fixed[0].place, sit.trip.mode, date, _t(end))
                if end + back > _m(fixed[0].start):
                    if err := put_fixed():
                        return err
                    continue
            break
        if today and not today.contains(_t(start), _t(end)):
            return f"{p.name} 영업시간 안에 못 들름"
        if end > day_end:
            return f"{p.name} 이날 일정 시간({_t(day_end):%H:%M}까지) 안에 못 끝남"
        if today and today.too_late(_t(start)):
            return f"{p.name} 입장 마감 지남"
        sid = item.id if isinstance(item, Stop) else p.id
        add(Stop(id=sid, place=p, start=_t(start), end=_t(end), cost=p.fee or 0, meal=meal), minutes)
    while fixed:
        if err := put_fixed():
            return err
    return sit.day.model_copy(update={"stops": stops, "legs": legs})


def best_order(sit: Situation, tools: MockToolbox, items: list[Stop | Place],
               roles: dict[str, str] | None = None) -> Day | str:
    """오류 없는 순서 중 이동이 가장 짧은 것. 원래 순서를 먼저 본다.
    순서가 많으면 직선거리 어림으로 먼저 걸러서 이동이 짧은 몇 개만 실제 이동시간으로 본다."""
    orders = list(itertools.permutations(items)) if len(items) <= MAX_PERMUTE else [tuple(items)]
    if len(orders) > REAL_ORDERS:
        rough = _Rough(tools)
        ranked = []
        for i, order in enumerate(orders):
            day = build(sit, rough, list(order), roles)
            if not isinstance(day, str) and not errors(sit, day):
                ranked.append((sum(leg.minutes for leg in day.legs), i, order))
        ranked.sort()
        orders = [o for _, _, o in ranked[:REAL_ORDERS]] or orders[:REAL_ORDERS]
    best, best_travel, reason = None, None, "남은 일정이 없음"
    for order in orders:
        day = build(sit, tools, list(order), roles)
        if isinstance(day, str):
            reason = day
            continue
        errs = errors(sit, day)
        if errs:
            reason = errs[0].message
            continue
        total = sum(leg.minutes for leg in day.legs)
        if best_travel is None or total < best_travel:
            best, best_travel = day, total
    return best if best else reason


# ---------------------------------------------------------------- 도구

class Workbench:
    """LLM 과 규칙이 같이 쓰는 도구. 만든 선택지를 id 로 들고 있다."""

    def __init__(self, sit: Situation, tools: MockToolbox):
        self.sit = sit
        self.tools = tools
        self.options: dict[str, Day] = {}

    def _used(self) -> set[str]:
        return {s.place.id for d in self.sit.trip.days for s in d.stops}

    def find_places(self, near_stop_id: str | None = None, side: str | None = None,
                    indoor_only: bool = True, kinds: list[str] | None = None) -> list[dict]:
        """바꿀 후보. 식당은 식당끼리, 이날 여는 곳만.
        실내만 찾을 땐 비 오는 날 태그 먼저. 그다음 원래 장소와 태그가 겹치는 곳 → 볼거리 → 영업시간 아는 곳 → 가까운 순."""
        sit = self.sit
        near = next((s for s in sit.todo if s.id == near_stop_id), None)
        center = _point(near.place) if near else sit.origin
        meal = near is not None and is_meal(near.place)
        used = self._used()
        like = set(near.place.tags) if near else set()
        out = []
        for p in self.tools.all_places():
            if p.id in used or is_meal(p) != meal or on_chuja(p) or SKIP_TAGS & set(p.tags):
                continue
            if p.id in sit.avoid or (kinds and kind(p) not in kinds):
                continue
            if indoor_only and p.indoor != "indoor":
                continue
            if side and side_of(_point(p)) != side:
                continue
            date = sit.day.date
            if closure_on(p.closed_weekdays, p.other_closures, date) or hours_on(p.hours, date) is False:
                continue
            km = haversine_km(center, _point(p))
            if not side and km > NEAR_KM:
                continue
            # 후보가 많아 길찾기 대신 직선거리로 어림. 실제 이동시간은 make_option 에서 다시 본다
            if _estimate_minutes(km, sit.trip.mode) > sit.max_move:
                continue
            out.append((km, p))
        out.sort(key=lambda x: (not (indoor_only and RAIN_TAGS & set(x[1].tags)),
                                -len(like & set(x[1].tags)), CATEGORY_RANK.get(x[1].category, 1),
                                x[1].hours is None, x[0]))
        return [{"place_id": p.id, "name": p.name, "category": kind(p), "indoor": p.indoor,
                 "side": side_of(_point(p)), "km": round(km, 1),
                 "hours": "?" if p.hours is None else "ok", "tags": p.tags[:5]}
                for km, p in out[:NEARBY_LIMIT]]

    def make_option(self, replace: dict[str, str] | None = None, drop: list[str] | None = None,
                    keep_order: bool = False, first: str | None = None) -> dict:
        """남은 일정에서 replace(stop_id -> place_id)대로 바꾸고 drop 은 빼고 순서를 다시 짠다. 둘 다 비면 순서만.
        keep_order 면 원래 순서 그대로 시각만 다시 붙인다 ("다음 곳 대신 쉬기", "기다렸다 들어가기")."""
        replace = replace or {}
        drop = set(drop or [])
        by_id = {p.id: p for p in self.tools.all_places()}
        movable = {s.id: s for s in self.sit.movable}
        for sid, pid in replace.items():
            if sid not in movable:
                return {"ok": False, "reason": f"{sid}: 바꿀 수 없는 일정 (지났거나 예약)"}
            if pid not in by_id:
                return {"ok": False, "reason": f"{pid}: 없는 장소"}
        if bad := drop - set(movable):
            return {"ok": False, "reason": f"{min(bad)}: 뺄 수 없는 일정 (지났거나 예약)"}
        items = [by_id[replace[s.id]] if s.id in replace else s for s in self.sit.movable if s.id not in drop]
        # first: 지금 바로 들를 곳을 맨 앞에 끼운다 ("비 그칠 때까지 근처 카페")
        if first:
            if first not in by_id:
                return {"ok": False, "reason": f"{first}: 없는 장소"}
            items.insert(0, by_id[first])
        # 식당 자리에 새로 넣는 식당은 원래 식사(점심·저녁)를 물려받는다
        roles = {pid: role for sid, pid in replace.items()
                 if (role := _meal(movable[sid], False))}
        if keep_order:
            day = build(self.sit, self.tools, items, roles)
            if not isinstance(day, str) and (errs := errors(self.sit, day)):
                day = errs[0].message
        else:
            day = best_order(self.sit, self.tools, items, roles)
        if isinstance(day, str):
            return {"ok": False, "reason": day}
        new_ids = set(replace.values()) | ({first} if first else set())
        cap = self.sit.max_move
        for j, s in enumerate(day.stops):
            if j and s.place.id in new_ids and day.legs[j - 1].minutes > cap:
                return {"ok": False, "reason": f"{s.place.name}까지 이동 {day.legs[j - 1].minutes}분 ({cap}분 넘음)"}
        if bad := _avoided(self.sit, day):
            return {"ok": False, "reason": f"{bad.place.name}: 여행자가 빼 달라고 한 곳"}
        oid = f"o{len(self.options) + 1}"
        self.options[oid] = day
        return {"ok": True, "option_id": oid,
                "stops": [f"{s.start:%H:%M}-{s.end:%H:%M} {s.place.name}({s.place.indoor})"
                          for s in day.stops if s not in self.sit.done],
                "travel_minutes": sum(leg.minutes for leg in day.legs)}


# ---------------------------------------------------------------- 규칙

def longest_gap(sit: Situation, day: Day) -> int:
    """지금부터 남은 일정에서 가장 긴 빈 시간(분): 이동을 빼고 아무것도 안 하는 시간."""
    gaps, prev_end = [], sit.now
    for i, s in enumerate(day.stops):
        if s in sit.done:
            continue
        leg = day.legs[i - 1].minutes if 0 < i <= len(day.legs) else 0
        gaps.append(_m(s.start) - prev_end - leg)
        prev_end = _m(s.end)
    return max(gaps, default=0)


def rest_first(bench: Workbench, drop: list[str] | None = None) -> dict | None:
    """근처 실내(카페 먼저, 없으면 아무 실내)에 먼저 들렀다가 원래 순서대로. 되는 첫 안."""
    for kinds in (["카페"], None):
        for c in bench.find_places(None, None, indoor_only=True, kinds=kinds)[:3]:
            r = bench.make_option(drop=drop, first=c["place_id"], keep_order=True)
            if r["ok"]:
                r["rest_name"] = c["name"]
                return r
    return None


def rule_plan(bench: Workbench, prefs: list[str] | None = None) -> list[tuple[str, str]]:
    """(option_id, 문구). 전략이 다른 안을 차례로 만들어 둔다: 순서 바꾸기 / 근처 실내로 바꾸기 /
    비 맞는 곳 빼기 / 비 안 오는 쪽 / 비 그칠 때까지 근처 실내에서 쉬기 / 다른 종류 실내.
    take() 가 앞에서부터 쓸 수 있는 3개를 고르니, 전략이 다른 것을 앞에 둔다. 취향은 아직 안 본다."""
    sit = bench.sit
    out = []
    conflicts = to_replace(sit)
    by_id = {p.id: p for p in bench.tools.all_places()}

    def swap(side: str | None, avoid: set[str] = frozenset(), kinds: list[str] | None = None) -> dict | None:
        # avoid: 이미 낸 안에 쓴 분류. 두 번째 실내 안은 다른 종류로
        cands = {c.id: [x["place_id"] for x in bench.find_places(c.id, side, indoor_only=side is None, kinds=kinds)
                        if x["category"] not in avoid]
                 for c in conflicts}
        if not cands:
            return None
        for k in range(NEARBY_LIMIT):
            pick, taken = {}, set()
            for sid, ids in cands.items():
                free = [i for i in ids if i not in taken]
                if not free:
                    return None
                pick[sid] = free[min(k, len(free) - 1)]
                taken.add(pick[sid])
            r = bench.make_option(pick)
            if r["ok"]:
                r["kinds"] = {kind(by_id[i]) for i in pick.values()}
                return r
        return None

    def add(r: dict | None, label: str) -> None:
        if r and r["ok"]:
            out.append((r["option_id"], label))

    # "박물관 말고 카페" -> 원하는 종류 안을 맨 앞에, 다른 안에도 뺀 곳과 같은 종류(박물관)는 다시 안 넣는다
    banned: set[str] = set()
    if sit.wish and sit.wish.want_kinds:
        want = list(sit.wish.want_kinds)
        banned = {kind(by_id[i]) for i in sit.avoid if i in by_id} - set(want)
        add(swap(None, kinds=want), "·".join(KIND_NAME.get(k, k) for k in want) + " 쪽으로 바꾸기")
    # 순서만 바꿔서 되면 가장 덜 바뀌는 안이라 맨 앞
    add(bench.make_option({}), "비 오는 동안 실내부터 가도록 순서 바꾸기" if conflicts else "지금 나와서 다음 일정으로")
    indoor = swap(None, banned) if conflicts else None
    add(indoor, "비 맞는 곳을 근처 실내로 바꾸기")
    # 비 맞는 실외를 빼고 남은 일정만 (예약·식사는 그대로)
    # 빼면 뒤 일정이 앞당겨져 또 비 시간에 들어갈 수 있어서, 그런 실외도 같이 뺀다 (몇 번까지)
    drop = {c.id for c in conflicts if not is_meal(c.place)}
    for _ in range(DROP_ROUNDS if drop else 0):
        r = bench.make_option(drop=sorted(drop))
        if r["ok"]:
            names = ", ".join(s.place.name for s in sit.movable if s.id in drop)
            if longest_gap(sit, bench.options[r["option_id"]]) <= LONG_GAP:
                add(r, f"비 맞는 {names} 빼고 여유 있게")
            else:
                # 오후가 통째로 비는 안은 쓸모가 없어서, 근처 실내(카페 먼저)에서 쉬는 시간을 붙인다
                add(rest_first(bench, sorted(drop)), f"비 맞는 {names} 빼고 근처 실내에서 쉬었다 가기")
            break
        day = build(sit, bench.tools, [s for s in sit.movable if s.id not in drop])
        more = set() if isinstance(day, str) else {
            v.stop_id for v in errors(sit, day) if v.type == "rain_outdoor"} - drop
        more = {s.id for s in sit.movable if s.id in more and not is_meal(s.place)}
        if not more:
            break
        drop |= more
    here = side_of(sit.origin)
    other = "east" if here == "west" else "west"
    # 비 맞는 시간에 저쪽은 비가 안 올 때만
    hours = {h for c in conflicts for h in range(c.start.hour, max(c.end.hour, c.start.hour + 1))}
    if conflicts and not sit.rainy[other] & hours:
        add(swap(other, banned), f"비 안 오는 {SIDE_NAME[other]}으로 옮기기")
    # 지금 비를 맞고 있으면: 근처 실내(카페 먼저)에 들렀다가 원래 일정대로
    if sit.cut and (r := rest_first(bench)):
        add(r, f"비 그칠 때까지 근처 {r['rest_name']}에서 쉬었다 가기")
    if indoor:
        add(swap(None, indoor["kinds"] | banned), "다른 종류 실내로 바꾸기")
    return out


# ---------------------------------------------------------------- LLM

INSTRUCTIONS = """제주 렌터카 여행 중에 비가 와서 남은 일정을 다시 짠다. 여행자가 고를 선택지 2~3개를 만든다.

- 시간 계산·영업시간·검사는 도구가 한다. 시각을 직접 정하지 않는다
- make_option 은 남은 일정의 순서를 다시 짜고 검사까지 한다. ok=false 면 이유를 보고 다른 후보로 다시 해본다
- 바꿀 장소는 find_places 결과 안에서만 고른다. 여행자 취향과 원래 장소의 분위기가 비슷한 곳을 우선한다
- 선택지는 서로 달라야 한다: 순서만 바꾸기 / 근처 실내로 바꾸기 / 종류가 다른 근처 실내로 바꾸기(예: 미술관 대신 카페) / 비 안 오는 쪽으로 옮기기 중에서
- 바꾼 장소로 가는 이동은 40분까지. 더 멀면 make_option 이 ok=false 를 준다
- 다 만들면 finish 로 option_id 와 한 줄 문구(여행자에게 보일 말, 25자 안쪽)를 낸다
- '여행자 요청'이 있으면 그걸 가장 먼저 맞춘다. 원하는 종류는 find_places 의 kinds 로 찾고, 빼 달라고 한 곳은 쓰지 않는다
"""

TOOLS = [
    {"name": "find_places",
     "description": "바꿀 후보 장소를 가까운 순으로 찾는다. 같은 종류(식당은 식당)만, 이날 여는 곳만.",
     "input_schema": {"type": "object", "properties": {
         "near_stop_id": {"type": "string", "description": "이 일정 근처에서 찾기"},
         "side": {"type": "string", "enum": ["west", "east"], "description": "이쪽에서만 찾기"},
         "indoor_only": {"type": "boolean", "description": "실내만 (기본 true)"},
         "kinds": {"type": "array", "items": {"type": "string", "enum": list(KIND_NAME)},
                   "description": "이 종류만 (문화시설=박물관·미술관·전시, 레포츠=체험)"},
     }}},
    {"name": "make_option",
     "description": "남은 일정에서 replace 대로 장소를 바꾸고 순서·시각을 다시 짠 뒤 검사한다. replace 가 비면 순서만 바꾼다.",
     "input_schema": {"type": "object", "properties": {
         "replace": {"type": "object", "additionalProperties": {"type": "string"},
                     "description": "stop_id -> place_id"},
     }}},
    {"name": "finish",
     "description": "여행자에게 보일 선택지를 낸다 (2~3개).",
     "input_schema": {"type": "object", "required": ["options"], "properties": {
         "options": {"type": "array", "items": {"type": "object", "required": ["option_id", "label"],
                                                "properties": {"option_id": {"type": "string"},
                                                               "label": {"type": "string"}}}},
     }}},
]


def _brief(sit: Situation, prefs: list[str]) -> str:
    lines = [INSTRUCTIONS, f"지금 {_t(sit.now):%H:%M}, {SIDE_NAME[side_of(sit.origin)]}에 있음"]
    for side, hours in sit.rainy.items():
        lines.append(f"{SIDE_NAME[side]} 비: " + (", ".join(f"{h}시" for h in sorted(hours)) or "없음"))
    if prefs:
        lines.append("취향: " + ", ".join(prefs))
    lines.append("남은 일정 (id | 시각 | 이름 | 분류 | 실내외 | 예약):")
    lines += [f"{s.id} | {s.start:%H:%M}-{s.end:%H:%M} | {s.place.name} | {s.place.category or '-'}"
              f" | {s.place.indoor} | {'예약' if s.fixed else '-'}" for s in sit.todo]
    if sit.cut:
        lines.append(f"지금 있는 {sit.cut.place.name}(실외)은 비 때문에 {sit.cut.end:%H:%M}에 끝냄")
    conflicts = rain_conflicts(sit)
    lines.append("비 맞는 일정: " + (", ".join(s.id for s in conflicts) or "없음"))
    if sit.wish:
        w = sit.wish
        lines.append(f"여행자 요청: \"{w.text}\"")
        if w.avoid_place_ids:
            lines.append("빼 달라고 한 곳: " + ", ".join(w.avoid_place_ids))
        if w.want_kinds:
            lines.append("원하는 종류: " + ", ".join(w.want_kinds))
        if w.closer:
            lines.append(f"더 가까운 곳으로 (바꾼 장소까지 {CLOSER_MOVE_MINUTES}분까지)")
    return "\n".join(lines)


class LLMReplanner:
    """Claude 가 도구를 골라 부른다. 실패하면 규칙으로."""

    def __init__(self, model: str = "claude-sonnet-5-5", client=None, strict: bool = False):
        self.model = model
        self.client = client
        self.strict = strict
        self.calls = 0
        self.usage = {"input": 0, "output": 0}

    def _client(self):
        if self.client is None:
            import anthropic

            # 도구 루프 한 번 호출. 넘기면 규칙 선택지로
            self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None,
                                              timeout=30, max_retries=1)
        return self.client

    def __call__(self, bench: Workbench, prefs: list[str]) -> list[tuple[str, str]]:
        try:
            return self._loop(bench, prefs)
        except Exception as e:  # LLM 이 안 되면 규칙으로 (평가는 strict 로 멈춤)
            if self.strict:
                raise
            log.warning("LLM 재계획 실패, 규칙으로: %s", type(e).__name__)
            return rule_plan(bench)

    def _loop(self, bench: Workbench, prefs: list[str]) -> list[tuple[str, str]]:
        messages = [{"role": "user", "content": _brief(bench.sit, prefs)}]
        for _ in range(MAX_TURNS):
            res = self._client().messages.create(model=self.model, max_tokens=2000,
                                                 tools=TOOLS, messages=messages)
            self.calls += 1
            self.usage["input"] += res.usage.input_tokens
            self.usage["output"] += res.usage.output_tokens
            uses = [b for b in res.content if b.type == "tool_use"]
            if res.stop_reason != "tool_use" or not uses:
                break
            messages.append({"role": "assistant", "content": res.content})
            results = []
            for use in uses:
                if use.name == "finish":
                    opts = (use.input or {}).get("options") or []
                    return [(o["option_id"], o["label"]) for o in opts
                            if isinstance(o, dict) and o.get("option_id") in bench.options and o.get("label")]
                out, is_error = self._run(bench, use.name, use.input or {})
                results.append({"type": "tool_result", "tool_use_id": use.id,
                                "content": json.dumps(out, ensure_ascii=False), "is_error": is_error})
            messages.append({"role": "user", "content": results})
        log.warning("LLM 재계획이 finish 없이 끝남")
        return []

    @staticmethod
    def _run(bench: Workbench, name: str, args: dict) -> tuple[object, bool]:
        try:
            if name == "find_places":
                return bench.find_places(args.get("near_stop_id"), args.get("side"),
                                         args.get("indoor_only", True), args.get("kinds")), False
            if name == "make_option":
                replace = args.get("replace") or {}
                if not isinstance(replace, dict):
                    return {"error": "replace 는 stop_id -> place_id"}, True
                return bench.make_option({str(k): str(v) for k, v in replace.items()}), False
        except Exception as e:  # noqa: BLE001  도구 오류는 LLM 에게 돌려준다
            return {"error": type(e).__name__}, True
        return {"error": f"없는 도구: {name}"}, True


def default_replanner():
    return LLMReplanner() if settings.anthropic_api_key else None


# ---------------------------------------------------------------- 진입

def _changed(before: Day, after: Day) -> list[str]:
    """시각·장소가 바뀌었거나 새로 들어간 일정, 그리고 빠진 일정."""
    old = {s.id: (s.place.id, s.start, s.end) for s in before.stops}
    now = {s.id for s in after.stops}
    return ([s.id for s in after.stops if old.get(s.id) != (s.place.id, s.start, s.end)]
            + [s.id for s in before.stops if s.id not in now])


def _avoided(sit: Situation, day: Day) -> Stop | None:
    """빼 달라고 한 곳이 아직 안 간 일정에 남아 있으면 그 일정 (예약은 못 빼니 봐준다)."""
    frozen = {s.id for s in sit.done} | {s.id for s in sit.todo if s.fixed}
    return next((s for s in day.stops if s.place.id in sit.avoid and s.id not in frozen), None)


def _keeps_frozen(sit: Situation, day: Day) -> bool:
    by_id = {s.id: s for s in day.stops}
    return (day.stops[: len(sit.done)] == sit.done
            and all(by_id.get(s.id) == s for s in sit.todo if s.fixed))


def replan_rain(req: t.ReplanIn, tools: MockToolbox, planner=None, prefs: list[str] | None = None) -> t.ReplanOut:
    tools = OneRequest(tools)
    sit = situation(req, tools)
    if sit is None:
        return t.ReplanOut(options=[])
    sit = with_pulled(sit, tools)
    if not (to_replace(sit) or sit.cut):
        return t.ReplanOut(options=[])
    bench = Workbench(sit, tools)
    options: list[t.ReplanOption] = []
    take(req, bench, (planner or rule_plan)(bench, prefs or []), options)
    if planner and len(options) < 2:
        # LLM 이 낸 것 중 쓸 수 있는 게 모자라면 규칙 선택지로 채운다 (같은 일정은 빼고)
        take(req, bench, rule_plan(bench), options)
    return t.ReplanOut(options=options)


def with_numbers(sit: Situation, day: Day, label: str) -> str:
    """문구 뒤에 고를 때 볼 숫자: 남은 이동 합계, 남은 일정의 빈 시간 합계(이동 뺀 쉬는 시간)."""
    move = free = 0
    prev_end = sit.now
    for i, s in enumerate(day.stops):
        if s in sit.done:
            continue
        leg = day.legs[i - 1].minutes if 0 < i <= len(day.legs) else 0
        move += leg
        free += max(0, _m(s.start) - prev_end - leg)
        prev_end = _m(s.end)
    return f"{label} (이동 {move}분, 여유 {free}분)"


def take(req: t.ReplanIn, bench: Workbench, picked: list[tuple[str, str]], options: list[t.ReplanOption]) -> None:
    """만든 선택지 중 쓸 수 있는 것만 options 에 붙인다: 지난 일정·예약 그대로, 검사 오류 없음, 겹치지 않음."""
    sit = bench.sit
    seen = {tuple((s.place.id, s.start) for s in o.trip.days[sit.day_index].stops) for o in options}
    for oid, label in picked:
        day = bench.options.get(oid)
        if (len(options) == MAX_OPTIONS or day is None or not _keeps_frozen(sit, day) or errors(sit, day)
                or _avoided(sit, day)):
            continue
        key = tuple((s.place.id, s.start) for s in day.stops)
        if key in seen:
            continue
        seen.add(key)
        days = list(req.trip.days)
        days[sit.day_index] = day
        trip = req.trip.model_copy(update={"days": days})
        options.append(t.ReplanOption(label=with_numbers(sit, day, label), trip=trip, changed_stop_ids=_changed(sit.day, day),
                                      violations=check(sit, day)))
