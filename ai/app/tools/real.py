"""카카오·기상청을 직접 부르는 도구. Spring 도구가 준비되기 전과 실패했을 때 대신 쓰고, 평가에도 쓴다.

이동시간·날씨의 원래 담당은 Spring 백엔드 도구다 (docs/api/backend-tools.openapi.json).
없거나 실패한 건 가짜 도구 값으로 이어간다.
"""

import datetime as dt

from app.config import settings
from app.schemas import tools as t
from app.schemas.itinerary import Place
from app.tools.kakao import KakaoDirections
from app.tools.kma import KmaForecast
from app.tools.mock import MockToolbox, haversine_km
from app.tools.routes import RouteBook


def _point(p: Place | t.LatLng) -> t.LatLng:
    return t.LatLng(lat=p.lat, lng=p.lng)


class RealToolbox(MockToolbox):
    def __init__(self, kakao: KakaoDirections | None = None, kma: KmaForecast | None = None,
                 book: RouteBook | None = None, **kw):
        super().__init__(**kw)
        self.kakao = kakao
        self.kma = kma
        # 운영: 짜고 검사할 땐 보수적 어림, 최종 일정만 카카오로 확인 (app/tools/routes.py, app/agent/confirm.py)
        self.book = book

    def travel_minutes(self, a, b, mode="car", date: dt.date | None = None, at: dt.time | None = None) -> int:
        if self.book is not None:
            return self.book.travel_minutes(a, b, mode, date, at)
        # 카카오는 차만. 출발 시각을 모르는 호출은 가짜 도구 값
        if self.kakao and mode == "car" and date and at:
            minutes = self.kakao.minutes(_point(a), _point(b), date, at)
            if minutes is not None:
                return minutes
        return super().travel_minutes(a, b, mode)

    def get_travel_time(self, req: t.TravelTimeIn) -> t.TravelTimeOut:
        if self.book is not None:
            minutes = self.book.travel_minutes(req.origin, req.dest, req.mode)
            return t.TravelTimeOut(minutes=minutes, distance_km=round(haversine_km(req.origin, req.dest), 1),
                                   source="estimate")
        if self.kakao and req.mode == "car" and req.depart_at:
            dep = req.depart_at
            minutes = self.kakao.minutes(req.origin, req.dest, dep.date(), dep.time())
            if minutes is not None:
                km = haversine_km(req.origin, req.dest)
                return t.TravelTimeOut(minutes=minutes, distance_km=round(km, 1), source="api")
        return super().get_travel_time(req)

    def get_weather(self, req: t.WeatherIn) -> t.WeatherOut:
        if self.kma:
            hours = self.kma.hourly(req.point, req.date)
            if hours:
                return t.WeatherOut(hours=hours)
        # 예보 범위 밖이거나 실패: 비 정보 없음
        return t.WeatherOut(hours=[]) if self.kma else super().get_weather(req)


_kakao: KakaoDirections | None = None
_kma: KmaForecast | None = None


def clients() -> tuple[KakaoDirections | None, KmaForecast | None]:
    """키가 있는 것만. 저장해 둔 값을 요청끼리 같이 쓰도록 한 번만 만든다."""
    global _kakao, _kma
    if settings.kakao_rest_api_key and _kakao is None:
        _kakao = KakaoDirections(settings.kakao_rest_api_key)
    if settings.data_go_kr_key and _kma is None:
        _kma = KmaForecast(settings.data_go_kr_key)
    return (_kakao if settings.kakao_rest_api_key else None,
            _kma if settings.data_go_kr_key else None)
