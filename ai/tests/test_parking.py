import datetime as dt

import pytest

from app import parking
from app.agent.understand import answer
from app.agent.validator import check_day
from app.parking import Lot, lot_row, nearby_text
from app.schemas.itinerary import Day, Place, Stop

DAY = dt.date(2026, 11, 3)
# 위도 0.001도 = 약 111m
FREE = Lot("아라일동 6120", 33.501, 126.5, "무료")
PAID = Lot("탑동 제1", 33.502, 126.5, "유료", 30, 1000)


@pytest.fixture
def lots(monkeypatch):
    def use(*items):
        monkeypatch.setattr(parking, "load_lots", lambda: items)
        parking.nearest.cache_clear()
    return use


def spot(**kw):
    return Place(id="a", name="식당", lat=33.5, lng=126.5, **kw)


def item(**kw):
    return {"prkplceNo": "1", "prkplceNm": "산방산 공영주차장", "prkplceType": "노외", "prkcmprt": "28",
            "latitude": "33.24", "longitude": "126.31", "parkingchrgeInfo": "무료", "basicTime": "0",
            "basicCharge": "0", "rdnmadr": "", "lnmadr": "서귀포시 안덕면", "referenceDate": "2026-10-15"} | kw


def test_lot_row_skips_missing_or_outside_coordinates():
    row = lot_row(item())
    assert row["spaces"] == 28 and row["basic_charge"] is None and row["address"] == "서귀포시 안덕면"
    assert lot_row(item(latitude="")) is None
    assert lot_row(item(latitude="37.8", longitude="127.1")) is None


def test_nearest_within_radius(lots):
    lots(PAID, FREE)
    assert nearby_text(33.5, 126.5) == "직선거리 약 110m에 공영주차장(무료)"
    assert nearby_text(33.505, 126.5) is None  # 가장 가까운 곳도 약 333m


def test_names_and_fees(lots):
    lots(PAID)
    assert nearby_text(33.502, 126.5) == "직선거리 약 10m에 탑동 제1 공영주차장(유료, 처음 30분 1,000원)"
    lots(Lot("서홍공영노외1주차장(서홍동주민센터 북서측)", 33.502, 126.5, "혼합"))
    assert nearby_text(33.502, 126.5) == "직선거리 약 10m에 서홍공영노외1주차장(시간대에 따라 유료)"


def test_answer_adds_lot_but_keeps_place_parking(lots):
    lots(FREE)
    near = "직선거리 약 110m에 공영주차장(무료)이 있어요."
    assert answer(spot(), "parking", DAY) == f"식당 주차 정보는 확인이 안 돼요. {near}"
    assert answer(spot(parking=False), "parking", DAY) == f"식당 주차장은 없어요. {near}"
    assert answer(spot(parking=True), "parking", DAY) == "식당 주차장 있어요."


def test_answer_without_lot_does_not_claim_none(lots):
    lots()
    assert answer(spot(), "parking", DAY) == "식당 주차 정보는 확인이 안 돼요."
    assert answer(spot(parking=False), "parking", DAY) == "식당 주차장은 없어요. 근처 주차장을 찾아봐야 해요."


def test_no_parking_warning_names_lot(lots):
    lots(FREE)
    day = Day(date=DAY, stops=[Stop(id="s", place=spot(parking=False), start=dt.time(10), end=dt.time(11))])
    found = [v for v in check_day(day, mode="car") if v.type == "no_parking"]
    assert [v.message for v in found] == ["식당은(는) 주차장이 없음. 직선거리 약 110m에 공영주차장(무료) 있음"]
    assert found[0].severity == "warning"
