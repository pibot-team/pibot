"""일정의 장소 고르기. 규칙(키 없을 때·테스트)과 LLM 두 가지.

후보는 graph 가 같은 함수로 만들어 넘긴다. 고르는 방식만 다르다.
시간 배치·영업시간·검사는 graph 의 코드가 한다. LLM 은 후보 id 만 고른다.
"""

import datetime as dt
import logging
import math
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel

from app.agent.kinds import is_cafe, is_meal, kind
from app.config import settings
from app.schemas import tools as t
from app.schemas.itinerary import Place

log = logging.getLogger(__name__)

WEEKDAYS = "월화수목금토일"
PACE = {"relaxed": "여유롭게", "normal": "보통", "packed": "빡빡하게"}
AREA = {"west": "서쪽 (애월·한림·한경·대정·안덕)", "east": "동쪽 (조천·구좌·성산·표선)",
        "south": "남쪽 (서귀포·중문·남원)", "city": "제주시 근처"}


@dataclass
class DayAsk:
    """하루치 고르기 요청."""

    date: dt.date
    area: str
    need_sights: int
    need_meal: bool
    # 이미 정해져서 유지할 장소
    keep: list[Place]
    sights: list[Place]
    meals: list[Place]
    rainy_hours: set[int] = field(default_factory=set)
    # 다시 고를 때: 검사에서 나온 문제
    feedback: list[str] = field(default_factory=list)
    # 저녁 식당 (저녁에 여는 곳만). need_meal 은 점심
    need_dinner: bool = False
    dinners: list[Place] = field(default_factory=list)
    # 이날 일정 시간 (첫날·마지막 날은 비행기 시간대로 짧아짐)
    start: dt.time | None = None
    end: dt.time | None = None

    @property
    def n_meals(self) -> int:
        return int(self.need_meal) + int(self.need_dinner)


class Selector(Protocol):
    def __call__(self, req: t.TripRequest, days: list[DayAsk]) -> dict[dt.date, list[Place]]: ...


CAFES_PER_DAY = 1


def _cafes(places: list[Place]) -> int:
    return sum(is_cafe(p) for p in places)


def same_name(a: Place, b: Place) -> bool:
    # 장소 데이터에 같은 가게가 두 번 들어간 곳이 있다 (이름 같고 수백 m 차이). 같은 곳으로 친다
    return a.id == b.id or a.name.replace(" ", "") == b.name.replace(" ", "")


def _has(out: list[Place], p: Place) -> bool:
    return any(same_name(p, q) for q in out)


def _fill(chosen: list[Place], pool: list[Place], need: int, cafes: int = 0) -> list[Place]:
    """pool 순서대로 need 개까지. 카페는 이미 있는 것(cafes) 포함 하루 CAFES_PER_DAY 곳까지."""
    out = list(chosen)
    cafes += _cafes(out)
    for p in pool:
        if len(out) >= need:
            break
        if _has(out, p) or (is_cafe(p) and cafes >= CAFES_PER_DAY):
            continue
        cafes += is_cafe(p)
        out.append(p)
    return out


def _meals(d: DayAsk, kept: list[Place], picked: list[Place] = ()) -> list[Place]:
    """유지한 식당 + 고른 식당, 모자라면 점심 후보·저녁 후보 순서로. 점심 다음 저녁 순."""
    out: list[Place] = []
    for p in [*kept, *picked]:
        if not _has(out, p):
            out.append(p)
    out = out[:d.n_meals]
    if d.need_meal and len(out) < d.n_meals and not kept:
        out += [p for p in d.meals if not _has(out, p)][:1]
    if d.need_dinner and len(out) < d.n_meals:
        for p in d.dinners:
            if len(out) < d.n_meals and not _has(out, p):
                out.append(p)
    return out


def rule_select(req: t.TripRequest, days: list[DayAsk]) -> dict[dt.date, list[Place]]:
    """후보 순서(태그 점수)대로 채운다. 원래 graph 의 select 와 같다."""
    out = {}
    for d in days:
        kept_sights = [p for p in d.keep if not is_meal(p)]
        kept_meals = [p for p in d.keep if is_meal(p)]
        sights = kept_sights + _fill([], d.sights, d.need_sights - len(kept_sights), _cafes(kept_sights))
        out[d.date] = sights + _meals(d, kept_meals)
    return out


# ---------------------------------------------------------------- LLM

class _DayPick(BaseModel):
    date: str
    place_ids: list[str]


class _Picks(BaseModel):
    days: list[_DayPick]


INSTRUCTIONS = """제주 렌터카 여행 일정에 넣을 장소를 고른다.

- 날짜마다 주어진 후보 목록 안에서만 id 를 고른다. 목록에 없는 id 는 쓰지 않는다
- 관광지는 날짜마다 정해진 개수만큼, 식당은 점심·저녁 정해진 곳만큼 고른다 (점심은 식당 후보, 저녁은 저녁 식당 후보에서)
- 여행자의 취향에 맞는 곳을 우선한다. 한 날에 비슷한 곳만 몰리지 않게 섞는다
- 비 예보 시간이 있으면 실외(outdoor) 장소는 피하고 실내(indoor)를 고른다
- 영업시간 미확인(hours=?) 장소는 다른 좋은 후보가 있으면 피한다
- 같은 장소를 두 날에 넣지 않는다
- 카페(분류=카페)는 관광지 칸으로 치고, 하루 1곳까지. 식당 후보에는 카페가 없다
- '유지' 장소는 그대로 두고 모자란 만큼만 더 고른다. '문제'가 있으면 그걸 피해서 고른다
"""

# 순서까지 정할 때 붙이는 지시. 시각은 코드가 정한다
ORDER_INSTRUCTIONS = """
방문 순서
- place_ids 는 그날 방문하는 순서대로 쓴다. '유지' 장소와 식당도 그 순서 안에 넣는다
- 사람이 실제로 다니는 흐름으로: 점심 식당은 점심(11:30~13:30), 저녁 식당은 저녁(17:30~19:30)에 도착하도록 둔다. 카페는 식사 뒤나 관광지 사이
- 일정 시간이 적혀 있으면 그 안에 끝나게 한다 (첫날 도착·마지막 날 출발)
- 같은 종류(카페-카페, 해변-해변)가 연달아 오지 않게 한다
- 위치가 가까운 곳끼리 묶어서, 같은 길을 왔다 갔다 하지 않게 한다
- 노을·바다 전망 명소는 늦은 오후, 비 예보 시간에는 실내가 오게 한다
- 시각은 쓰지 않는다. 코드가 순서대로 이동시간·영업시간을 계산한다. 안 맞으면 '문제'로 알려 준다
"""
DIRECTIONS = "북북동동남남서서"


def _where(p: Place, center: tuple[float, float]) -> str:
    """하루 후보 중심에서 어느 쪽으로 몇 km. 동선을 묶는 데 쓴다."""
    dy = (p.lat - center[0]) * 111
    dx = (p.lng - center[1]) * 111 * math.cos(math.radians(center[0]))
    km = math.hypot(dx, dy)
    if km < 1:
        return "중심"
    angle = math.degrees(math.atan2(dx, dy)) % 360
    return f"{DIRECTIONS[int((angle + 22.5) // 45) % 8]} {km:.0f}km"


def _line(p: Place, center: tuple[float, float] | None = None) -> str:
    hours = "?" if p.hours is None else "ok"
    fee = f"{p.fee:,}원" if p.fee else "무료" if p.fee == 0 else "?"
    tags = ",".join(p.tags[:5])
    where = f" | {_where(p, center)}" if center else ""
    return f"{p.id} | {p.name} | {kind(p)} | {p.indoor} | hours={hours} | {fee} | {tags}{where}"


def prompt(req: t.TripRequest, days: list[DayAsk], ordered: bool = False) -> str:
    lines = [
        INSTRUCTIONS + (ORDER_INSTRUCTIONS if ordered else ""),
        f"취향: {', '.join(req.preferences) or '없음'} / 강도: {PACE[req.pace]}"
        + (f" / 입장료 예산 {req.budget:,}원" if req.budget else ""),
        "후보 형식: id | 이름 | 분류 | 실내외 | 영업시간 | 요금 | 태그" + (" | 위치" if ordered else ""),
    ]
    for d in days:
        everyone = d.keep + d.sights + d.meals
        center = ((sum(p.lat for p in everyone) / len(everyone), sum(p.lng for p in everyone) / len(everyone))
                  if ordered and everyone else None)
        meals = "·".join(m for m, need in (("점심", d.need_meal), ("저녁", d.need_dinner)) if need)
        lines += ["", f"## {d.date.isoformat()}({WEEKDAYS[d.date.weekday()]}) {AREA[d.area]}",
                  f"관광지 {d.need_sights}곳" + (f", 식당 {d.n_meals}곳({meals})" if meals else "")]
        if d.start and d.end:
            lines.append(f"일정 시간: {d.start:%H:%M}~{d.end:%H:%M}")
        if d.rainy_hours:
            lines.append(f"비 예보: {min(d.rainy_hours)}시~{max(d.rainy_hours) + 1}시")
        if d.keep:
            lines.append("유지: " + ", ".join(f"{p.id}({p.name})" for p in d.keep))
            if ordered:
                lines += [_line(p, center) for p in d.keep]
        for msg in d.feedback:
            lines.append(f"문제: {msg}")
        lines.append("관광지 후보:")
        lines += [_line(p, center) for p in d.sights]
        if d.need_meal:
            lines.append("식당 후보:")
            lines += [_line(p, center) for p in d.meals]
        if d.need_dinner:
            lines.append("저녁 식당 후보:")
            lines += [_line(p, center) for p in d.dinners]
    return "\n".join(lines)


class LLMSelector:
    """Claude 가 후보 중에서 고른다. 실패하거나 모자라면 규칙으로 채운다.

    ordered=True 면 방문 순서까지 정한다 (graph 가 그 순서 그대로 시각을 붙인다).
    """

    def __init__(self, model: str = "claude-sonnet-5-5", client=None, strict: bool = False,
                 ordered: bool = True):
        self.model = model
        self.client = client
        self.ordered = ordered
        self.fell_back = False
        # 평가에서는 실패를 규칙으로 덮지 않고 멈춘다 (크레딧 부족 등이 결과에 섞이지 않게)
        self.strict = strict
        # 평가용: 호출 수, 토큰, 규칙으로 메운 자리 수
        self.calls = 0
        self.usage = {"input": 0, "output": 0}
        self.filled = 0

    def _client(self):
        if self.client is None:
            import anthropic

            # 여러 날을 한 번에 고르느라 길다. 넘기면 규칙으로
            self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None,
                                              timeout=60, max_retries=1)
        return self.client

    def __call__(self, req: t.TripRequest, days: list[DayAsk]) -> dict[dt.date, list[Place]]:
        if not days:
            return {}
        # LLM 이 실패해 규칙으로 고른 회차는 순서도 규칙(가까운 곳부터, 식당은 점심)으로 붙인다
        self.fell_back = False
        try:
            res = self._client().messages.parse(
                model=self.model, max_tokens=16000,  # 생각(adaptive thinking)도 여기서 나간다
                messages=[{"role": "user", "content": prompt(req, days, self.ordered)}],
                output_format=_Picks,
            )
            self.calls += 1
            self.usage["input"] += res.usage.input_tokens
            self.usage["output"] += res.usage.output_tokens
            picked = {p.date: p.place_ids for p in (res.parsed_output.days if res.parsed_output else [])}
        except Exception as e:  # LLM 이 안 되면 규칙으로 (평가는 strict 로 멈춤)
            if self.strict:
                raise
            log.warning("LLM 장소 고르기 실패, 규칙으로: %s", type(e).__name__)
            self.fell_back = True
            picked = {}
        return {d.date: self._apply(d, picked.get(d.date.isoformat(), [])) for d in days}

    def _apply(self, d: DayAsk, ids: list[str]) -> list[Place]:
        """후보에 있는 id 만, 개수에 맞게. 모자라면 규칙 순서로 채운다."""
        sight_by = {p.id: p for p in d.sights}
        meal_by = {p.id: p for p in [*d.meals, *d.dinners]}
        kept_sights = [p for p in d.keep if not is_meal(p)]
        kept_meals = [p for p in d.keep if is_meal(p)]
        need = max(0, d.need_sights - len(kept_sights))
        cafes = _cafes(kept_sights)
        sights = _fill([], [sight_by[i] for i in dict.fromkeys(ids) if i in sight_by], need, cafes)
        picked = [meal_by[i] for i in dict.fromkeys(ids) if i in meal_by]
        before = len(sights)
        sights = _fill(sights, d.sights, need, cafes)
        self.filled += len(sights) - before
        meals = _meals(d, kept_meals, picked)
        self.filled += max(0, len(meals) - min(d.n_meals, len({p.id for p in [*kept_meals, *picked]})))
        chosen = kept_sights + sights + meals
        if not self.ordered:
            return chosen
        # LLM 이 쓴 순서대로. LLM 이 안 쓴 것(유지·채운 곳)은 뒤에
        rank = {i: n for n, i in enumerate(dict.fromkeys(ids))}
        return sorted(chosen, key=lambda p: rank.get(p.id, len(rank)))


def default_selector() -> Selector:
    return LLMSelector() if settings.anthropic_api_key else rule_select
