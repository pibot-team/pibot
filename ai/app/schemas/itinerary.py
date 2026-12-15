"""일정 JSON 스키마.

엔진(Planner, Validator)과 여행 중 재계획, 앱 화면이 모두 이 형식을 주고받는다.
필드를 바꿀 때는 두 담당이 같이 확인한다.
"""

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

from app.hours.model import Hours, Notice

Indoor = Literal["indoor", "outdoor", "mixed", "unknown"]
TravelMode = Literal["car", "transit", "walk"]


class Place(BaseModel):
    id: str
    name: str
    lat: float
    lng: float
    category: str | None = None
    indoor: Indoor = "unknown"
    # 기간·요일별 영업시간 규칙. None 이면 미확인. 추측해서 채우지 않는다.
    hours: Hours | None = None
    # 매주 쉬는 요일 (0=월 ... 6=일). None 이면 미확인
    closed_weekdays: list[int] | None = Field(default_factory=list)
    # 설 당일, 추석 연휴, 명절, 1월 1일, 매달 2·4주 월 같은 휴무
    other_closures: list[str] = Field(default_factory=list)
    # 원문에 있는 알아둘 문구 (날씨, 조기 마감 등)
    notices: list[Notice] = Field(default_factory=list)
    parking: bool | None = None
    # 주차 원문에 붙은 안내 (예: "요금 (무료)", "소형 40대"). 답할 때 그대로 보여 준다
    parking_note: str | None = None
    typical_stay_minutes: int | None = None
    # 어른 한 명 입장료. 0 이면 무료, None 이면 미확인
    fee: int | None = None
    # 대상별 요금이나 덧붙는 안내 (예: "성인 2,000원, 청소년·어린이 1,000원", "체험료 별도")
    fee_note: str | None = None
    tags: list[str] = Field(default_factory=list)
    source: str | None = None
    # 좌표가 도로에서 멀 수 있어 입구·주차 확인이 필요한 곳 (산 번지에 주차 불가). 재계획 새 후보로는 안 쓴다
    access_check: bool = False
    # 관광공사 대표 사진 1장 (https). 없는 곳이 많다. 쓸 때 "사진 한국관광공사" 표시
    image_url: str | None = None


class Stop(BaseModel):
    id: str
    place: Place
    start: dt.time
    end: dt.time
    # 예약한 식당·숙소처럼 재계획 때 건드리지 않는 일정
    fixed: bool = False
    cost: int = 0
    # 식당이면 점심인지 저녁인지. 재계획 때 이 시간대 안에서만 옮긴다
    meal: Literal["lunch", "dinner"] | None = None


class Leg(BaseModel):
    """stops[i] -> stops[i + 1] 이동."""

    mode: TravelMode = "car"
    minutes: int


class Day(BaseModel):
    date: dt.date
    stops: list[Stop]
    legs: list[Leg] = Field(default_factory=list)
    # 이날 일정을 짤 수 있는 시간 (첫날·마지막 날은 비행기 시간대로 정함). None 이면 제한 없음
    start_at: dt.time | None = None
    end_at: dt.time | None = None


class Trip(BaseModel):
    region: str
    start_date: dt.date
    end_date: dt.date
    mode: TravelMode = "car"
    budget: int | None = None
    days: list[Day]


ViolationType = Literal[
    "closed_day",
    "outside_hours",
    "hours_unknown",
    "travel_time",
    "rain_outdoor",
    "budget",
    "invalid_time",
    "missing_meal",
    "no_parking",
    # 입장 마감·마지막 주문 뒤에 도착
    "last_entry",
    # 원문 안내 (날씨, 조기 마감)와 일정이 겹침
    "notice",
    # 비행기 시간대로 정한 이날 일정 시간 밖
    "outside_day",
]


class Violation(BaseModel):
    type: ViolationType
    severity: Literal["error", "warning"] = "error"
    date: dt.date | None = None
    stop_id: str | None = None
    message: str
