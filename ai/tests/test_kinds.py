import datetime as dt

from app.agent.kinds import is_cafe, is_meal, island_of, kind, new_pick_ok, on_island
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


def test_ferry_islands_are_out_but_coast_is_not():
    chuja = Place(id="c", name="추자도 카페", lat=33.935, lng=126.32, category="음식점", tags=["카페"])
    udo = Place(id="u", name="검멀레해변", lat=33.5, lng=126.96)
    seongsan = Place(id="s", name="제주 성산항", lat=33.4725, lng=126.9299)
    hyeopjae = Place(id="h", name="협재해수욕장", lat=33.3937, lng=126.2394)
    assert island_of(chuja) == "추자도" and island_of(udo) == "우도"
    assert not on_island(seongsan) and not on_island(hyeopjae)
    assert not on_island(place("성산 카페", tags=["카페"]))


def test_access_check_places_are_not_new_picks():
    oreum = Place(id="g", name="괴오름", lat=33.3575, lng=126.3731, access_check=True)
    assert not new_pick_ok(oreum) and new_pick_ok(Place(id="s", name="새별오름", lat=33.3663, lng=126.3576))


def test_cafe_by_tag_ending_in_cafe():
    assert is_cafe(place("바이아", tags=["세화카페", "제주오션뷰카페"]))
    assert not is_cafe(place("두도", tags=["서귀포카페", "레스토랑"]))


def test_access_check_rule_and_warning():
    from app.places import needs_access_check

    assert needs_access_check("제주특별자치도 제주시 애월읍 봉성리 산41", "불가능")
    assert not needs_access_check("제주특별자치도 제주시 애월읍 봉성리 산 59-8", "가능")
    assert not needs_access_check("제주특별자치도 제주시 애월읍 애월로 1", "불가능")
    oreum = Place(id="g", name="괴오름", lat=33.3575, lng=126.3731, category="관광지", access_check=True)
    day = Day(date=dt.date(2026, 12, 18), stops=[Stop(id="s1", place=oreum, start=dt.time(10), end=dt.time(11))])
    warn = [v for v in check_day(day) if v.type == "notice"]
    assert warn and warn[0].severity == "warning" and "확인 필요" in warn[0].message


def test_ferry_request_is_answered_and_counted():
    from app.agent import ferry
    from app.agent import understand as un

    at = dt.datetime(2026, 12, 18, 10)
    loc = t.LatLng(lat=33.45, lng=126.5)
    out = un.understand(t.UnderstandIn(message="내일 우도 가고 싶어", at=at, location=loc))
    assert out.kind == "question" and "배를 타고" in out.answer and out.event is None
    un.understand(t.UnderstandIn(message="가파도에 들어갈래", at=at, location=loc))
    # 섬을 보기만 하는 말은 아니다
    assert ferry.asked_island("비양도 보이는 카페 추천해줘") is None
    assert ferry.counts() == {"우도": 1, "가파도": 1}


def test_not_sight_names():
    from app.agent.kinds import not_sight
    from app.schemas.itinerary import Place

    def place(name, category="관광지"):
        return Place(id=name, name=name, category=category, lat=33.4, lng=126.5)

    for name in ("제이제이 필라테스요가", "낙산약국", "한림동물병원", "킹스짐", "몽story애견미용실"):
        assert not_sight(place(name)), name
    for name in ("올리브영 제주한라병원점", "방주교회", "이안도자공방", "본태박물관"):
        assert not not_sight(place(name)), name
