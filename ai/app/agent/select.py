"""일정의 장소 고르기. 규칙(키 없을 때·테스트)과 LLM 두 가지.

후보는 graph 가 같은 함수로 만들어 넘긴다. 고르는 방식만 다르다.
시간 배치·영업시간·검사는 graph 의 코드가 한다. LLM 은 후보 id 만 고른다.
"""

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel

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


class Selector(Protocol):
    def __call__(self, req: t.TripRequest, days: list[DayAsk]) -> dict[dt.date, list[Place]]: ...


def rule_select(req: t.TripRequest, days: list[DayAsk]) -> dict[dt.date, list[Place]]:
    """후보 순서(태그 점수)대로 채운다. 원래 graph 의 select 와 같다."""
    out = {}
    for d in days:
        kept_sights = [p for p in d.keep if p.category != "음식점"]
        kept_meals = [p for p in d.keep if p.category == "음식점"]
        sights = kept_sights + d.sights[: max(0, d.need_sights - len(kept_sights))]
        meals = kept_meals or (d.meals[:1] if d.need_meal else [])
        out[d.date] = sights + meals
    return out


# ---------------------------------------------------------------- LLM

class _DayPick(BaseModel):
    date: str
    place_ids: list[str]


class _Picks(BaseModel):
    days: list[_DayPick]


INSTRUCTIONS = """제주 렌터카 여행 일정에 넣을 장소를 고른다.

- 날짜마다 주어진 후보 목록 안에서만 id 를 고른다. 목록에 없는 id 는 쓰지 않는다
- 관광지는 날짜마다 정해진 개수만큼, 식당은 1곳 고른다
- 여행자의 취향에 맞는 곳을 우선한다. 한 날에 비슷한 곳만 몰리지 않게 섞는다
- 비 예보 시간이 있으면 실외(outdoor) 장소는 피하고 실내(indoor)를 고른다
- 영업시간 미확인(hours=?) 장소는 다른 좋은 후보가 있으면 피한다
- 같은 장소를 두 날에 넣지 않는다
- 방문 순서와 시각은 정하지 않는다. 코드가 정한다
- '유지' 장소는 그대로 두고 모자란 만큼만 더 고른다. '문제'가 있으면 그걸 피해서 고른다
"""


def _line(p: Place) -> str:
    hours = "?" if p.hours is None else "ok"
    fee = f"{p.fee:,}원" if p.fee else "무료" if p.fee == 0 else "?"
    tags = ",".join(p.tags[:5])
    return f"{p.id} | {p.name} | {p.category or '-'} | {p.indoor} | hours={hours} | {fee} | {tags}"


def prompt(req: t.TripRequest, days: list[DayAsk]) -> str:
    lines = [
        INSTRUCTIONS,
        f"취향: {', '.join(req.preferences) or '없음'} / 강도: {PACE[req.pace]}"
        + (f" / 입장료 예산 {req.budget:,}원" if req.budget else ""),
        "후보 형식: id | 이름 | 분류 | 실내외 | 영업시간 | 요금 | 태그",
    ]
    for d in days:
        lines += ["", f"## {d.date.isoformat()}({WEEKDAYS[d.date.weekday()]}) {AREA[d.area]}",
                  f"관광지 {d.need_sights}곳" + (", 식당 1곳" if d.need_meal else "")]
        if d.rainy_hours:
            lines.append(f"비 예보: {min(d.rainy_hours)}시~{max(d.rainy_hours) + 1}시")
        if d.keep:
            lines.append("유지: " + ", ".join(f"{p.id}({p.name})" for p in d.keep))
        for msg in d.feedback:
            lines.append(f"문제: {msg}")
        lines.append("관광지 후보:")
        lines += [_line(p) for p in d.sights]
        if d.need_meal:
            lines.append("식당 후보:")
            lines += [_line(p) for p in d.meals]
    return "\n".join(lines)


class LLMSelector:
    """Claude 가 후보 중에서 고른다. 실패하거나 모자라면 규칙으로 채운다."""

    def __init__(self, model: str = "claude-sonnet-5-5", client=None, strict: bool = False):
        self.model = model
        self.client = client
        # 평가에서는 실패를 규칙으로 덮지 않고 멈춘다 (크레딧 부족 등이 결과에 섞이지 않게)
        self.strict = strict
        # 평가용: 호출 수, 토큰, 규칙으로 메운 자리 수
        self.calls = 0
        self.usage = {"input": 0, "output": 0}
        self.filled = 0

    def _client(self):
        if self.client is None:
            import anthropic

            self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None)
        return self.client

    def __call__(self, req: t.TripRequest, days: list[DayAsk]) -> dict[dt.date, list[Place]]:
        if not days:
            return {}
        try:
            res = self._client().messages.parse(
                model=self.model, max_tokens=4000,
                messages=[{"role": "user", "content": prompt(req, days)}],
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
            picked = {}
        return {d.date: self._apply(d, picked.get(d.date.isoformat(), [])) for d in days}

    def _apply(self, d: DayAsk, ids: list[str]) -> list[Place]:
        """후보에 있는 id 만, 개수에 맞게. 모자라면 규칙 순서로 채운다."""
        sight_by = {p.id: p for p in d.sights}
        meal_by = {p.id: p for p in d.meals}
        kept_sights = [p for p in d.keep if p.category != "음식점"]
        kept_meals = [p for p in d.keep if p.category == "음식점"]
        need = max(0, d.need_sights - len(kept_sights))
        sights = [sight_by[i] for i in dict.fromkeys(ids) if i in sight_by][:need]
        meals = kept_meals or [meal_by[i] for i in ids if i in meal_by][:1]
        for p in d.sights:
            if len(sights) >= need:
                break
            if p not in sights:
                sights.append(p)
                self.filled += 1
        if d.need_meal and not meals and d.meals:
            meals = d.meals[:1]
            self.filled += 1
        return kept_sights + sights + meals


def default_selector() -> Selector:
    return LLMSelector() if settings.anthropic_api_key else rule_select
