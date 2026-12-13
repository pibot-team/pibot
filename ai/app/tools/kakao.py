"""카카오모빌리티 미래 길찾기로 차 이동시간 구하기.

- 출발 시각을 넣으면 그 시간대 교통을 반영한다 (같은 구간·같은 시각은 메모리에 저장)
- 지난 날짜는 다가오는 같은 요일·시각으로 묻는다 (평가처럼 과거 날짜로 짤 때)
- 도로를 못 찾거나 API 가 안 되면 None. 부르는 쪽이 가짜 도구 값으로 대신한다
"""

import datetime as dt
import logging
import math

import httpx

from app.schemas import tools as t

log = logging.getLogger(__name__)

URL = "https://apis-navi.kakaomobility.com/v1/future/directions"
TIMEOUT = 3
# 주차하고 걸어가는 시간
PARKING_MINUTES = 5
# 교통은 시간 단위로만 다르게 본다 (같은 구간을 10분마다 다시 묻지 않게)
BUCKET_MINUTES = 60


class KakaoDirections:
    def __init__(self, key: str, client: httpx.Client | None = None):
        self.key = key
        self.client = client or httpx.Client(timeout=TIMEOUT)
        self.cache: dict[str, int | None] = {}
        self.calls = 0
        # 실패한 호출 수 (한도 초과·시간 초과 등). 재계획은 이게 늘면 어림값으로 바꾼다
        self.failures = 0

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
        key = f"{a.lng:.5f},{a.lat:.5f}>{b.lng:.5f},{b.lat:.5f}@{dep:%Y%m%d%H%M}"
        if key in self.cache:
            return self.cache[key]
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
            return None
        self.calls += 1
        code = route.get("result_code")
        # 0 = 성공, 104 = 출발지와 도착지가 5m 이내, 그 밖(102 도로 없음 등)은 못 찾음
        sec = route["summary"]["duration"] if code == 0 else 0 if code == 104 else None
        self.cache[key] = sec
        return sec

    def minutes(self, a: t.LatLng, b: t.LatLng, date: dt.date, at: dt.time) -> int | None:
        sec = self.seconds(a, b, date, at)
        if sec is None:
            return None
        return math.ceil(sec / 60) + (PARKING_MINUTES if sec else 0)
