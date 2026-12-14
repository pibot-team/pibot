"""카카오모빌리티 미래 길찾기로 차 이동시간 구하기.

- 출발 시각을 넣으면 그 시간대 교통을 반영한다
- 응답값은 저장하지 않는다 (카카오 정책: 저장·캐싱 금지, 실시간 요청에 따른 호출만). 부를 때마다 묻는다
- 지난 날짜는 다가오는 같은 요일·시각으로 묻는다 (평가처럼 과거 날짜로 짤 때)
- 도로를 못 찾거나 API 가 안 되면 None. 부르는 쪽이 가짜 도구 값으로 대신한다
"""

import datetime as dt
import logging
import math
from collections import Counter

import httpx

from app.schemas import tools as t

log = logging.getLogger(__name__)

URL = "https://apis-navi.kakaomobility.com/v1/future/directions"
TIMEOUT = 3
# 주차하고 걸어가는 시간
PARKING_MINUTES = 5
# 출발 시각은 10분 단위로 묻는다
BUCKET_MINUTES = 10


def failure_kind(e: Exception) -> str:
    """실패 종류 이름. 응답 내용은 남기지 않는다."""
    if isinstance(e, httpx.TimeoutException):
        return "시간 초과"
    if isinstance(e, httpx.HTTPStatusError):
        try:
            if e.response.json().get("code") == -10:
                return "한도 초과"
        except ValueError:
            pass
        return f"HTTP {e.response.status_code}"
    if isinstance(e, httpx.HTTPError):
        return "연결 실패"
    return "응답 형식"


class KakaoDirections:
    def __init__(self, key: str, client: httpx.Client | None = None):
        self.key = key
        self.client = client or httpx.Client(timeout=TIMEOUT)
        self.calls = 0
        # 실패한 호출 수 (한도 초과·시간 초과 등). 재계획은 이게 늘면 어림값으로 바꾼다
        self.failures = 0
        # 요청을 실제로 보낸 수 (예산 장부는 이것만 센다)
        self.sent = 0
        # 못 받은 이유별 수와 마지막 이유. 응답값은 남기지 않고 종류만 센다
        self.reasons: Counter = Counter()
        self.last_error: str | None = None

    @staticmethod
    def departure(date: dt.date, at: dt.time, today: dt.date | None = None) -> dt.datetime:
        today = today or dt.date.today()
        if date < today:
            ahead = (date.weekday() - today.weekday()) % 7 or 7
            date = today + dt.timedelta(days=ahead)
        minute = at.minute // BUCKET_MINUTES * BUCKET_MINUTES
        return dt.datetime.combine(date, dt.time(at.hour, minute))

    def seconds(self, a: t.LatLng, b: t.LatLng, date: dt.date, at: dt.time) -> int | None:
        dep = self.departure(date, at)
        self.last_error = None
        self.sent += 1
        try:
            res = self.client.get(URL, headers={"Authorization": f"KakaoAK {self.key}"}, params={
                "origin": f"{a.lng},{a.lat}", "destination": f"{b.lng},{b.lat}",
                "departure_time": dep.strftime("%Y%m%d%H%M"),
            })
            res.raise_for_status()
            route = res.json()["routes"][0]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            # 일시적인 실패일 수 있어 저장하지 않는다
            log.warning("카카오 길찾기 실패: %s", type(e).__name__)
            self.failures += 1
            self._why(failure_kind(e))
            return None
        self.calls += 1
        code = route.get("result_code")
        # 0 = 성공, 104 = 출발지와 도착지가 5m 이내, 그 밖(102 도로 없음 등)은 못 찾음
        if code == 0:
            return route["summary"]["duration"]
        if code == 104:
            return 0
        self._why(f"길 못 찾음 (코드 {code})")
        return None

    def _why(self, reason: str) -> None:
        self.last_error = reason
        self.reasons[reason] += 1

    def minutes(self, a: t.LatLng, b: t.LatLng, date: dt.date, at: dt.time) -> int | None:
        sec = self.seconds(a, b, date, at)
        if sec is None:
            return None
        return math.ceil(sec / 60) + (PARKING_MINUTES if sec else 0)
