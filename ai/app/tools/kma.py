"""기상청 단기예보로 시간별 비 예보 구하기.

- 공공데이터포털 키(DATA_GO_KR_KEY) 하나로 쓴다
- 위경도를 기상청 5km 격자로 바꿔서 묻는다. 같은 격자·같은 발표 시각은 메모리에 저장
- 단기예보는 앞으로 사흘 정도만 있다. 그 밖의 날짜나 실패하면 빈 목록 (비 정보 없음)
"""

import datetime as dt
import logging
import math
import re
from urllib.parse import unquote

import httpx

from app.schemas import tools as t

log = logging.getLogger(__name__)

URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"
TIMEOUT = 5
# 하루 8번 발표 (02시부터 3시간마다), 발표 10분 뒤부터 받을 수 있다
BASE_HOURS = (2, 5, 8, 11, 14, 17, 20, 23)
READY_MINUTES = 10
ROWS = 1000


def to_grid(lat: float, lng: float) -> tuple[int, int]:
    """위경도 -> 기상청 격자 (nx, ny). 기상청이 공개한 람베르트 투영 변환식."""
    earth_km, grid_km, xo, yo = 6371.00877, 5.0, 43, 136
    slat1, slat2, olon, olat = map(math.radians, (30.0, 60.0, 126.0, 38.0))
    r = earth_km / grid_km
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(
        math.tan(math.pi / 4 + slat2 / 2) / math.tan(math.pi / 4 + slat1 / 2))
    sf = math.tan(math.pi / 4 + slat1 / 2) ** sn * math.cos(slat1) / sn
    ro = r * sf / math.tan(math.pi / 4 + olat / 2) ** sn
    ra = r * sf / math.tan(math.pi / 4 + math.radians(lat) / 2) ** sn
    theta = math.radians(lng) - olon
    theta = (theta + math.pi) % (2 * math.pi) - math.pi
    theta *= sn
    return int(ra * math.sin(theta) + xo + 0.5), int(ro - ra * math.cos(theta) + yo + 0.5)


def base_time(now: dt.datetime) -> tuple[str, str]:
    """지금 받을 수 있는 가장 최근 발표 (날짜, 시각)."""
    ready = now - dt.timedelta(minutes=READY_MINUTES)
    hour = max((h for h in BASE_HOURS if h <= ready.hour), default=None)
    if hour is None:
        ready -= dt.timedelta(days=1)
        hour = BASE_HOURS[-1]
    return ready.strftime("%Y%m%d"), f"{hour:02d}00"


def rain_mm(value: str) -> float:
    """PCP 값: '강수없음', '1mm 미만', '1.5mm', '30.0~50.0mm', '50.0mm 이상'."""
    if "없음" in value:
        return 0.0
    if "미만" in value:
        return 0.5
    found = re.findall(r"[\d.]+", value)
    return float(found[0]) if found else 0.0


class KmaForecast:
    def __init__(self, key: str, client: httpx.Client | None = None):
        # 포털에서 받은 키가 인코딩돼 있을 수 있어 풀어서 쓴다 (httpx 가 다시 인코딩)
        self.key = unquote(key)
        self.client = client or httpx.Client(timeout=TIMEOUT)
        self.cache: dict[tuple, list[dict] | None] = {}
        self.calls = 0

    def _items(self, nx: int, ny: int, now: dt.datetime) -> list[dict] | None:
        base_date, base = base_time(now)
        key = (nx, ny, base_date, base)
        if key in self.cache:
            return self.cache[key]
        items, page = [], 1
        try:
            while True:
                res = self.client.get(URL, params={
                    "serviceKey": self.key, "pageNo": page, "numOfRows": ROWS, "dataType": "JSON",
                    "base_date": base_date, "base_time": base, "nx": nx, "ny": ny,
                })
                res.raise_for_status()
                body = res.json()["response"]
                if body["header"]["resultCode"] != "00":
                    raise ValueError(body["header"]["resultMsg"])
                items += body["body"]["items"]["item"]
                self.calls += 1
                if page * ROWS >= body["body"]["totalCount"]:
                    break
                page += 1
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
            log.warning("기상청 예보 실패: %s", type(e).__name__)
            return None
        self.cache[key] = items
        return items

    def hourly(self, point: t.LatLng, date: dt.date, now: dt.datetime | None = None) -> list[t.HourlyWeather]:
        items = self._items(*to_grid(point.lat, point.lng), now or dt.datetime.now())
        if not items:
            return []
        day = date.strftime("%Y%m%d")
        by_hour: dict[int, dict[str, str]] = {}
        for it in items:
            if it["fcstDate"] == day:
                by_hour.setdefault(int(it["fcstTime"][:2]), {})[it["category"]] = it["fcstValue"]
        return [t.HourlyWeather(hour=h, rain_prob=int(v.get("POP", 0)), rain_mm=rain_mm(v.get("PCP", "강수없음")),
                                temp_c=float(v["TMP"]) if "TMP" in v else None)
                for h, v in sorted(by_hour.items())]
