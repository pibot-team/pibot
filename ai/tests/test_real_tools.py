import datetime as dt

import httpx

from app.agent import entry
from app.schemas import tools as t
from app.tools.kakao import KakaoDirections
from app.tools.kma import KmaForecast, base_time, rain_mm, to_grid
from app.tools.mock import MockToolbox
from app.tools.real import RealToolbox

JEJU = t.LatLng(lat=33.4996, lng=126.5312)
SEOGWIPO = t.LatLng(lat=33.2541, lng=126.5600)
DAY = dt.date(2026, 12, 1)


def client(handler):
    seen = []

    def wrap(req: httpx.Request):
        seen.append(req)
        return handler(req)

    return httpx.Client(transport=httpx.MockTransport(wrap)), seen


def kakao_reply(code=0, sec=1500):
    return lambda req: httpx.Response(200, json={"routes": [{"result_code": code, "summary": {"duration": sec}}]})


# ---------------------------------------------------------------- 카카오

def test_kakao_minutes_with_parking_and_no_cache():
    c, seen = client(kakao_reply(sec=1500))
    kakao = KakaoDirections("k", c)
    # 지난 날짜는 다음 주로 바뀌므로 테스트는 늘 앞으로의 날짜로
    future = dt.date.today() + dt.timedelta(days=3)
    assert kakao.minutes(JEJU, SEOGWIPO, future, dt.time(10, 25)) == 25 + 5
    # 카카오 정책상 응답값을 저장하지 않는다: 같은 구간·시각도 다시 묻는다
    assert kakao.minutes(JEJU, SEOGWIPO, future, dt.time(10, 25)) == 30
    assert len(seen) == 2
    assert seen[0].headers["Authorization"] == "KakaoAK k"
    assert seen[0].url.params["departure_time"] == f"{future:%Y%m%d}1020"


def test_kakao_no_road_and_same_place():
    kakao = KakaoDirections("k", client(kakao_reply(code=102))[0])
    assert kakao.minutes(JEJU, SEOGWIPO, DAY, dt.time(10)) is None
    kakao = KakaoDirections("k", client(kakao_reply(code=104))[0])
    assert kakao.minutes(JEJU, JEJU, DAY, dt.time(10)) == 0


def test_kakao_error_is_not_cached():
    calls = []

    def flaky(req):
        calls.append(1)
        return httpx.Response(500) if len(calls) == 1 else kakao_reply()(req)

    kakao = KakaoDirections("k", client(flaky)[0])
    assert kakao.minutes(JEJU, SEOGWIPO, DAY, dt.time(10)) is None
    assert kakao.minutes(JEJU, SEOGWIPO, DAY, dt.time(10)) == 30


def test_kakao_past_date_uses_next_same_weekday():
    dep = KakaoDirections.departure(dt.date(2026, 11, 3), dt.time(14, 30), today=dt.date(2026, 11, 28))
    assert dep.weekday() == dt.date(2026, 11, 3).weekday()
    assert dep.date() > dt.date(2026, 11, 28)
    assert dep.time() == dt.time(14, 30)


# ---------------------------------------------------------------- 기상청

def test_grid_matches_kma_table():
    # 기상청 격자: 제주시 (53, 38), 서울 종로 (60, 127)
    assert to_grid(33.4996, 126.5312) == (53, 38)
    assert to_grid(37.5729, 126.9794) == (60, 127)


def test_base_time_waits_ten_minutes_after_release():
    assert base_time(dt.datetime(2026, 11, 28, 5, 5)) == ("20261128", "0200")
    assert base_time(dt.datetime(2026, 11, 28, 5, 15)) == ("20261128", "0500")
    assert base_time(dt.datetime(2026, 11, 28, 1, 0)) == ("20261127", "2300")


def test_rain_mm_text():
    assert rain_mm("강수없음") == 0
    assert rain_mm("1mm 미만") == 0.5
    assert rain_mm("2.5mm") == 2.5
    assert rain_mm("30.0~50.0mm") == 30
    assert rain_mm("50.0mm 이상") == 50


def kma_reply(rows):
    items = [{"fcstDate": d, "fcstTime": h, "category": c, "fcstValue": v} for d, h, c, v in rows]
    return lambda req: httpx.Response(200, json={"response": {
        "header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
        "body": {"totalCount": len(items), "items": {"item": items}}}})


NOW = dt.datetime(2026, 12, 1, 8, 30)
ROWS = [("20261201", "1300", "POP", "80"), ("20261201", "1300", "PCP", "3.0mm"),
        ("20261201", "1300", "TMP", "12"), ("20261201", "1400", "POP", "20"),
        ("20261201", "1400", "PCP", "강수없음"), ("20261202", "1300", "POP", "90")]


def test_kma_hourly_for_one_day():
    c, seen = client(kma_reply(ROWS))
    kma = KmaForecast("a%2Bb", c)
    hours = kma.hourly(JEJU, DAY, NOW)
    assert [(h.hour, h.rain_prob, h.rain_mm, h.temp_c) for h in hours] == [(13, 80, 3.0, 12.0), (14, 20, 0.0, None)]
    # 인코딩된 키를 풀어서 보낸다
    assert seen[0].url.params["serviceKey"] == "a+b"
    assert (seen[0].url.params["nx"], seen[0].url.params["ny"]) == ("53", "38")
    kma.hourly(JEJU, DAY, NOW)
    assert len(seen) == 1


def test_kma_error_gives_no_hours():
    kma = KmaForecast("k", client(lambda req: httpx.Response(200, json={"response": {
        "header": {"resultCode": "30", "resultMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR"}}}))[0])
    assert kma.hourly(JEJU, DAY, NOW) == []


# ---------------------------------------------------------------- 진짜 도구

def test_real_toolbox_uses_kakao_then_falls_back():
    tools = RealToolbox(KakaoDirections("k", client(kakao_reply(code=102))[0]))
    mock = MockToolbox().travel_minutes(JEJU, SEOGWIPO)
    assert tools.travel_minutes(JEJU, SEOGWIPO, "car", DAY, dt.time(10)) == mock
    tools = RealToolbox(KakaoDirections("k", client(kakao_reply(sec=600))[0]))
    assert tools.travel_minutes(JEJU, SEOGWIPO, "car", DAY, dt.time(10)) == 15
    # 출발 시각을 모르거나 차가 아니면 부르지 않는다
    assert tools.travel_minutes(JEJU, SEOGWIPO) == mock
    assert tools.travel_minutes(JEJU, SEOGWIPO, "walk", DAY, dt.time(10)) == MockToolbox().travel_minutes(
        JEJU, SEOGWIPO, "walk")


def test_real_toolbox_rainy_hours_from_kma():
    tools = RealToolbox(kma=KmaForecast("k", client(kma_reply(ROWS))[0]))
    tools.kma.hourly(JEJU, DAY, NOW)  # 발표 시각을 고정해서 미리 받아 둔다
    tools.kma.hourly = lambda point, date, now=None, f=tools.kma.hourly: f(point, date, NOW)
    assert tools.rainy_hours(JEJU, DAY) == {13}


def test_default_tools_without_keys_are_mock_values():
    tools = entry.default_tools()
    assert tools.kakao is None and tools.kma is None
    assert tools.rainy_hours(JEJU, DAY) == set()
