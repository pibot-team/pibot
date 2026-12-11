import datetime as dt

from app.agent.kinds import is_cafe, is_meal, kind, on_chuja
from app.agent.select import DayAsk, rule_select
from app.agent.validator import check_day
from app.schemas import tools as t
from app.schemas.itinerary import Day, Place, Stop


def place(name, category="음식점", tags=(), **kw):
    return Place(id=name, name=name, lat=33.45, lng=126.9, category=category, tags=list(tags), **kw)


def test_cafe_by_tag_or_name():
    assert is_cafe(place("랜딩커피", tags=["성산", "카페", "바다뷰"]))
    assert is_cafe(place("빵하우스", tags=["베이커리"]))
    assert is_cafe(place("오션뷰 cafe"))
    assert kind(place("랜딩커피", tags=["카페"])) == "카페"


def test_restaurant_with_cafe_tag_is_meal():
    steak = place("빅토리아", tags=["레스토랑", "스테이크", "카페"])
    assert not is_cafe(steak) and is_meal(steak)


def test_only_restaurants_are_meals():
    assert is_meal(place("갈치조림집", tags=["식당", "갈치조림"]))
    assert not is_meal(place("랜딩커피", tags=["카페"]))
    assert not is_meal(place("성산일출봉", category="관광지"))


def test_cafe_at_lunch_is_not_lunch():
    cafe = place("랜딩커피", tags=["카페"], indoor="indoor")
    sea = place("해변", category="관광지", indoor="outdoor")
    day = Day(date=dt.date(2026, 12, 18), stops=[
        Stop(id="a", place=sea, start=dt.time(10), end=dt.time(11)),
        Stop(id="c", place=cafe, start=dt.time(12), end=dt.time(13)),
        Stop(id="b", place=sea.model_copy(update={"id": "해변2"}), start=dt.time(14), end=dt.time(15)),
    ])
    assert "missing_meal" in {v.type for v in check_day(day)}


def test_rule_select_takes_one_cafe_a_day():
    cafes = [place(f"카페{i}", tags=["카페"]) for i in range(3)]
    sights = [place(f"관광지{i}", category="관광지") for i in range(3)]
    ask = DayAsk(date=dt.date(2026, 12, 18), area="east", need_sights=3, need_meal=False,
                 keep=[], sights=cafes + sights, meals=[])
    req = t.TripRequest(region="jeju", start_date="2026-12-18", end_date="2026-12-18", preferences=["카페"])
    picked = rule_select(req, [ask])[ask.date]
    assert sum(is_cafe(p) for p in picked) == 1 and len(picked) == 3


def test_chuja_is_out():
    chuja = Place(id="c", name="추자도 카페", lat=33.935, lng=126.32, category="음식점", tags=["카페"])
    assert on_chuja(chuja)
    assert not on_chuja(place("성산 카페", tags=["카페"]))


def test_cafe_by_tag_ending_in_cafe():
    assert is_cafe(place("바이아", tags=["세화카페", "제주오션뷰카페"]))
    assert not is_cafe(place("두도", tags=["서귀포카페", "레스토랑"]))
