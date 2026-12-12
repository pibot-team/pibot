"""하루에 일정을 짤 수 있는 시간과 넣을 것.

첫날·마지막 날은 비행기 시간대(오전·점심쯤·오후·저녁)를 대충 받아서
렌터카 받기·반납, 공항 이동 시간을 뺀 만큼만 짠다.
관광지 수는 쓸 수 있는 시간으로 정하고, 여행 강도는 상한으로만 쓴다.
"""

import datetime as dt
from dataclasses import dataclass

from app.schemas import tools as t
from app.tools.mock import DAY_END

DAY_START = dt.time(9, 30)
# 도착 시간대 → 첫 일정 시작 (도착 뒤 렌터카 받는 데 1시간쯤)
ARRIVE_START = {
    "morning": dt.time(11, 0),
    "noon": dt.time(14, 0),
    "afternoon": dt.time(16, 0),
    "evening": dt.time(18, 0),
}
# 출발 시간대 → 마지막 일정 끝 (반납·공항 이동·수속). 오전 출발이면 일정 없음
DEPART_END = {
    "morning": None,
    "noon": dt.time(10, 30),
    "afternoon": dt.time(13, 30),
    "evening": dt.time(16, 0),
}
LUNCH_AT = dt.time(12, 0)
DINNER_AT = dt.time(18, 0)
LUNCH_MINUTES = 60
# 관광지 하나에 머무는 시간 + 이동을 대충 이만큼으로 본다. 빡빡할수록 짧게 보고 더 넣는다
MINUTES_PER_SIGHT = {"relaxed": 110, "normal": 90, "packed": 75}
SIGHTS_CAP = {"relaxed": 4, "normal": 5, "packed": 6}


def _m(time: dt.time) -> int:
    return time.hour * 60 + time.minute


@dataclass(frozen=True)
class DayWindow:
    start: dt.time
    end: dt.time
    lunch: bool
    dinner: bool
    sights: int

    @property
    def empty(self) -> bool:
        return self.end <= self.start


def day_window(req: t.TripRequest, date: dt.date) -> DayWindow:
    start, end = DAY_START, DAY_END
    if date == req.start_date and req.arrive_part:
        start = ARRIVE_START[req.arrive_part]
    if date == req.end_date and req.depart_part:
        end = DEPART_END[req.depart_part] or start
    if end <= start:
        return DayWindow(start, start, False, False, 0)
    # 식사 시간이 일정 시간 안에 다 들어오면 넣는다
    lunch = _m(start) <= _m(LUNCH_AT) + 30 and _m(end) >= _m(LUNCH_AT) + 90
    dinner = _m(start) <= _m(DINNER_AT) + 30 and _m(end) >= _m(DINNER_AT) + 90
    # 관광지는 저녁 전까지만 (저녁 뒤엔 일정을 안 넣는다)
    until = min(_m(end), _m(DINNER_AT)) if dinner else _m(end)
    free = until - _m(start) - LUNCH_MINUTES * lunch
    sights = min(SIGHTS_CAP[req.pace], max(0, int(free / MINUTES_PER_SIGHT[req.pace] + 0.5)))
    return DayWindow(start, end, lunch, dinner, sights)
