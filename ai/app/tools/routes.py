"""요청 한 번 동안 쓰는 이동시간.

- 일정을 짜고 검사할 때는 직선거리 어림을 보수적으로 늘린 값(careful_minutes)을 쓴다. 카카오는 안 부른다
- 최종 일정의 구간만 confirm 으로 카카오에 실시간으로 묻는다 (예산 안에서). 받은 값은 이 요청 안에서만 쓰고
  요청이 끝나면 버린다 (저장하지 않는다)
- 카카오를 못 부르면(예산 상한, 실패, 시간 초과) 어림값 그대로 두고 rough 로 표시한다
"""

import datetime as dt
import logging
import math
import time
from collections import Counter

from app.schemas import tools as t
from app.tools.mock import PARKING_MINUTES, ROAD_FACTOR, SPEED_KMH, haversine_km

log = logging.getLogger(__name__)

# 검사용 어림: (직선거리 어림) × 1.2 + 5분. 카카오 9,307구간(12/13까지 저장했다가 지운 값)에서
# 실제 시간(주차 포함)의 95.5% 를 덮었다. 비율만 곱하면 짧은 구간은 모자라고 긴 구간은 과했다
CAREFUL_RATIO = 1.2
CAREFUL_PLUS = 5
# 요청 한 번에 카카오 확인에 쓰는 시간 상한(초). 넘으면 남은 구간은 어림값으로 (한 번 시간 제한 3초가 더해질 수 있음)
CONFIRM_BUDGET_SEC = 6
# 카카오가 이만큼 실패하면 (한도 초과 등) 남은 구간은 어림값으로
FAIL_LIMIT = 2


def rough_minutes(a, b, mode: str = "car") -> int:
    km = haversine_km(t.LatLng(lat=a.lat, lng=a.lng), t.LatLng(lat=b.lat, lng=b.lng))
    return round(km * ROAD_FACTOR / SPEED_KMH[mode] * 60) + PARKING_MINUTES[mode]


def careful_minutes(a, b, mode: str = "car") -> int:
    if mode != "car":
        return rough_minutes(a, b, mode)
    return math.ceil(rough_minutes(a, b, mode) * CAREFUL_RATIO + CAREFUL_PLUS)


def _key(a, b, mode: str) -> tuple:
    return (round(a.lat, 5), round(a.lng, 5), round(b.lat, 5), round(b.lng, 5), mode)


class RouteBook:
    def __init__(self, kakao=None, budget=None, user: str | None = None, seconds: float = CONFIRM_BUDGET_SEC):
        self.kakao = kakao
        self.budget = budget
        self.user = user
        self.seconds = seconds
        # 이번 요청에서 카카오로 확인한 값 (요청이 끝나면 버림)
        self.real: dict[tuple, int] = {}
        # 확인하려 했지만 못 해서 어림값으로 둔 구간
        self.rough: set[tuple] = set()
        # 어림값으로 둔 이유별 구간 수 (평가 기록용, 응답값은 없음)
        self.reasons: Counter = Counter()
        self.asked = 0
        # 확인하려던 구간 (카카오 없이 돌리면 예상 호출 수)
        self.wanted: set[tuple] = set()
        self.over: set[tuple] = set()
        # 확인 결과: 날·선택지마다 몇 단계에서 됐는지 (1 그대로, 2 최소 조정, 3 다시 짬, 4 못 고침)
        self.stages: list[int] = []
        self._start: float | None = None
        self._fail0 = self._failures()

    def _failures(self) -> int:
        return getattr(self.kakao, "failures", 0) or 0

    def travel_minutes(self, a, b, mode: str = "car", date: dt.date | None = None, at: dt.time | None = None) -> int:
        """짜고 검사할 때: 확인한 값이 있으면 그 값, 없으면 보수적 어림."""
        return self.real.get(_key(a, b, mode)) or careful_minutes(a, b, mode)

    def known(self, a, b, mode: str = "car") -> bool:
        return _key(a, b, mode) in self.real

    def confirm(self, a, b, mode: str, date: dt.date, at: dt.time) -> int:
        """최종 일정의 한 구간을 카카오에 실시간으로 묻는다. 못 물으면 어림값."""
        key = _key(a, b, mode)
        if key in self.real:
            return self.real[key]
        if mode == "car" and key not in self.wanted:
            self.wanted.add(key)
        if self._start is None:
            self._start = time.monotonic()
        if mode != "car" or self.kakao is None:
            return careful_minutes(a, b, mode)
        skip = ("요청당 확인 시간 넘김" if time.monotonic() - self._start > self.seconds
                else "실패가 쌓여 그만 물음" if self._failures() - self._fail0 >= FAIL_LIMIT
                else "예산 상한" if self.budget is not None and not self.budget.allows(self.user) else None)
        if skip:
            if key not in self.rough:
                log.info("카카오 확인 못 함 (%s), 어림값으로", skip)
                self.reasons[skip] += 1
            self.rough.add(key)
            return careful_minutes(a, b, mode)
        self.asked += 1
        sent0 = getattr(self.kakao, "sent", None)
        minutes = self.kakao.minutes(t.LatLng(lat=a.lat, lng=a.lng), t.LatLng(lat=b.lat, lng=b.lng), date, at)
        # 장부에는 요청이 실제로 나간 것만 적는다
        if self.budget is not None and (sent0 is None or self.kakao.sent > sent0):
            self.budget.record(self.user)
        if minutes is None:
            if key not in self.rough:
                self.reasons[getattr(self.kakao, "last_error", None) or "카카오 실패"] += 1
            self.rough.add(key)
            return careful_minutes(a, b, mode)
        self.real[key] = minutes
        # 검사에 쓴 어림보다 실제가 길었던 구간 (구간 단위 위반률)
        if minutes > careful_minutes(a, b, mode):
            self.over.add(key)
        return minutes
