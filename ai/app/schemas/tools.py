"""도구와 에이전트 진입점의 입출력 형식.

- 백엔드 도구: 결과가 항상 같은 계산. 에이전트가 골라서 호출한다.
- AI 도구: RAG 검색, 일정 검사.
- 진입점: 백엔드 API가 에이전트를 부를 때 쓰는 형식.

여기 있는 모델이 그대로 LLM 도구 설명(JSON 스키마)이 된다.
필드를 바꿀 때는 PR에서 서로 확인한다.
"""

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.itinerary import Day, Indoor, Place, Stop, TravelMode, Trip, Violation


class LatLng(BaseModel):
    lat: float
    lng: float


# ---------------------------------------------------------------- 백엔드 도구


class TravelTimeIn(BaseModel):
    """두 지점 사이 이동시간."""

    origin: LatLng
    dest: LatLng
    mode: TravelMode = "car"
    depart_at: dt.datetime | None = None


class TravelTimeOut(BaseModel):
    minutes: int
    distance_km: float
    # estimate = API 실패 시 직선거리로 추정한 값
    source: Literal["api", "cache", "estimate"]


class RouteStop(BaseModel):
    place: Place
    stay_minutes: int
    # 예약처럼 시간이 정해진 방문. 최적화할 때 이 시각은 움직이지 않는다.
    fixed_start: dt.time | None = None


class OptimizeRouteIn(BaseModel):
    """고른 장소들의 방문 순서와 도착 시각을 정한다."""

    date: dt.date
    start_at: dt.time
    start_point: LatLng | None = None
    end_point: LatLng | None = None
    mode: TravelMode = "car"
    stops: list[RouteStop]


class OptimizeRouteOut(BaseModel):
    day: Day
    total_travel_minutes: int
    # 시간이 모자라 넣지 못한 장소 id
    unplaced: list[str] = Field(default_factory=list)


class WeatherIn(BaseModel):
    point: LatLng
    date: dt.date


class HourlyWeather(BaseModel):
    hour: int
    rain_prob: int
    rain_mm: float
    temp_c: float | None = None


class WeatherOut(BaseModel):
    hours: list[HourlyWeather]


class ParkingIn(BaseModel):
    point: LatLng
    radius_m: int = 500


class ParkingLot(BaseModel):
    name: str
    lat: float
    lng: float
    walk_minutes: int | None = None
    fee: str | None = None
    hours: str | None = None


class ParkingOut(BaseModel):
    lots: list[ParkingLot]


class PlaceDetailIn(BaseModel):
    place_id: str


class PlaceDetail(Place):
    overview: str | None = None
    # TourAPI 원문 (이용시간, 쉬는날 등). hours 파싱 결과와 같이 둔다.
    usage_text: str | None = None
    phone: str | None = None


# ---------------------------------------------------------------- AI 도구


class SearchPlacesIn(BaseModel):
    """취향·조건으로 장소 찾기 (RAG)."""

    query: str
    near: LatLng | None = None
    radius_km: float | None = None
    open_at: dt.datetime | None = None
    indoor: list[Indoor] | None = None
    exclude_ids: list[str] = Field(default_factory=list)
    limit: int = 10


class PlaceHit(BaseModel):
    place: Place
    score: float
    # 영업시간 미확인처럼 방문 전에 알아야 할 것. 추천 이유와 따로 둔다.
    warnings: list[str] = Field(default_factory=list)


class SearchPlacesOut(BaseModel):
    hits: list[PlaceHit]


class ValidateTripIn(BaseModel):
    trip: Trip
    rainy_hours_by_date: dict[dt.date, list[int]] = Field(default_factory=dict)


class ValidateTripOut(BaseModel):
    violations: list[Violation]


# ---------------------------------------------------------------- 진입점 (백엔드 -> 에이전트)


# 오전 / 점심쯤 / 오후 / 저녁
DayPart = Literal["morning", "noon", "afternoon", "evening"]


class TripRequest(BaseModel):
    region: str
    start_date: dt.date
    end_date: dt.date
    mode: TravelMode = "car"
    travelers: int = 1
    budget: int | None = None
    preferences: list[str] = Field(default_factory=list)
    pace: Literal["relaxed", "normal", "packed"] = "normal"
    start_point: LatLng | None = None
    # 비행기 시간대. 첫날 제주 도착, 마지막 날 제주 출발. 비우면 첫날 아침부터 마지막 날 저녁까지 짠다
    arrive_part: DayPart | None = None
    depart_part: DayPart | None = None


class PlanTripOut(BaseModel):
    trip: Trip
    # 재계획 후에도 남은 위반 (경고 포함)
    violations: list[Violation] = Field(default_factory=list)


EventType = Literal["rain", "waiting", "delay", "tired", "closed", "free_time"]


class TripEvent(BaseModel):
    type: EventType
    at: dt.datetime
    location: LatLng
    # 웨이팅·지연 시간
    minutes: int | None = None
    # 휴무를 발견한 장소
    place_id: str | None = None
    # 사용자가 한 말 그대로
    message: str | None = None


# 다시 짤 때 원하는 종류. 문화시설=박물관·미술관·전시, 레포츠=체험·액티비티
WantKind = Literal["카페", "문화시설", "레포츠", "쇼핑", "관광지"]


class ReplanWish(BaseModel):
    """선택지를 보고 사용자가 '미술관 말고 카페', '너무 멀어'처럼 다시 짜 달라고 한 것."""

    # 사용자가 한 말 그대로. LLM 재계획이 읽는다
    text: str
    # 빼 달라고 한 장소
    avoid_place_ids: list[str] = Field(default_factory=list)
    want_kinds: list[WantKind] = Field(default_factory=list)
    # 더 가까운 곳으로 (바꾼 장소까지 이동 20분까지)
    closer: bool = False


class ReplanIn(BaseModel):
    trip: Trip
    event: TripEvent
    wish: ReplanWish | None = Field(default=None, description="/agent/understand 가 revise 로 돌려준 wish 를 그대로")


class ReplanOption(BaseModel):
    label: str
    trip: Trip
    # 시각·장소가 바뀌었거나 새로 들어간 일정과, 빠진 일정 (빠진 건 trip 에 없다)
    changed_stop_ids: list[str]
    # 이미 검사한 결과. /tools/validate-trip 으로 다시 검사하지 않아도 된다
    # (비는 장소가 있는 쪽 예보로 본다. validate-trip 은 아직 날짜 단위)
    violations: list[Violation] = Field(
        default_factory=list,
        description="이미 검사한 결과. validate-trip 으로 다시 검사하지 않아도 됨. 비는 장소가 있는 쪽 예보 기준",
    )


class ReplanOut(BaseModel):
    # 2~3개. 사용자가 고른다.
    options: list[ReplanOption]
    # options: 선택지를 냈다 (1개 이상) / no_change: 이 상황이 남은 일정에 영향 없음 (options 는 빈 목록, message 를 보여 준다)
    status: Literal["options", "no_change"] = "options"
    message: str | None = None


class ChatTurn(BaseModel):
    role: Literal["user", "pibot"]
    text: str


class UnderstandIn(BaseModel):
    # 사용자가 채팅에 쓴 말 그대로
    message: str
    at: dt.datetime
    location: LatLng
    # 이 말 바로 앞의 대화. 최근 6줄까지 본다
    history: list[ChatTurn] = Field(default_factory=list)
    # 직전에 보여 준 재계획 선택지 ("첫 번째로", "미술관 말고"를 알아듣는 데 쓴다)
    shown_options: list[ReplanOption] = Field(default_factory=list)
    # 지금 여행 일정. "거기 주차돼?" 같은 질문에 답하는 데 쓴다
    trip: Trip | None = None


UnderstandKind = Literal["rain", "delay", "waiting", "tired", "closed", "free_time",
                         "choose", "revise", "keep", "question", "none"]


class UnderstandOut(BaseModel):
    kind: UnderstandKind = Field(description=(
        "rain·delay·waiting·tired·closed: event 로 /agent/replan. free_time: event 의 시각·위치로 /agent/fill-gap. "
        "choose: shown_options[option_index] 를 반영. revise: event·wish 로 /agent/replan 다시. "
        "keep: 바꾸지 않음. question: answer 를 그대로 보여 줌. none: 일정과 상관없는 말"))
    # 상황(rain·delay·waiting·tired·closed·free_time)과 revise 일 때
    event: TripEvent | None = None
    # choose 일 때. shown_options 의 순번 (0부터)
    option_index: int | None = None
    # revise 일 때
    wish: ReplanWish | None = None
    # question 일 때. 무엇에 대한 질문인지와 답 (데이터에 없으면 '확인 안 됨'이라고 답한다)
    place_id: str | None = None
    answer: str | None = None
    source: Literal["llm", "rule"] = Field(description="LLM 이 알아들었는지, 키가 없거나 실패해서 규칙으로 했는지")


class FillGapIn(BaseModel):
    location: LatLng
    now: dt.datetime
    # 다음 고정 일정 시작 시각
    until: dt.datetime
    next_stop: Stop | None = None
    mode: TravelMode = "car"
    preferences: list[str] = Field(default_factory=list)
    exclude_ids: list[str] = Field(default_factory=list)


class GapSuggestion(BaseModel):
    place: Place
    travel_minutes: int
    stay_minutes: int
    reason: str
    warnings: list[str] = Field(default_factory=list)


class FillGapOut(BaseModel):
    suggestions: list[GapSuggestion]
