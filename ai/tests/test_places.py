from app.places import _row, https


def test_https_upgrades_http_only():
    assert https("http://tong.visitkorea.or.kr/a.jpg") == "https://tong.visitkorea.or.kr/a.jpg"
    assert https("https://tong.visitkorea.or.kr/a.jpg") == "https://tong.visitkorea.or.kr/a.jpg"
    assert https(None) is None
    assert https("") is None


def test_row_carries_image_url():
    base = ("p1", "카페", 33.2, 126.3, "음식점", "indoor", None, [], [], [], None, None, None, [])
    tail = (None, None, None, None)
    assert _row(base + ("http://tong.visitkorea.or.kr/a.jpg",) + tail).image_url == "https://tong.visitkorea.or.kr/a.jpg"
    assert _row(base + (None,) + tail).image_url is None


def test_parse_parking():
    from app.places import parse_parking

    assert parse_parking("가능") == (True, None)
    assert parse_parking("불가능") == (False, None)
    assert parse_parking("가능요금 (무료)") == (True, "요금 (무료)")
    assert parse_parking("가능(소형 40대 / 대형 6대)") == (True, "소형 40대 / 대형 6대")
    assert parse_parking("주차가능") == (True, None)
    assert parse_parking("무료 주차") == (True, "무료")
    assert parse_parking("없음") == (False, None)
    # 큰 차만 안 되는 곳. 렌터카는 세울 수 있다
    assert parse_parking("가능 (14인승 이상 주차 불가)") == (True, "14인승 이상 주차 불가")
    assert parse_parking("불가 (마을 공영주차장 이용 가능)") == (False, None)
    assert parse_parking("협소함") == (None, None)
    assert parse_parking(None) == (None, None)


def test_row_splits_glued_tags_and_reads_parking():
    p = _row(("p1", "오늘의바다", 33.2, 126.5, "음식점", "indoor", None, [], [], [], None, None, None,
              ["오늘의바다，서귀포카페，오션뷰카페"], None, "가능(무료)", "제주 서귀포시 1", None, None))
    assert not p.access_check
    assert p.tags == ["오늘의바다", "서귀포카페", "오션뷰카페"]
    assert p.parking is True and p.parking_note == "무료"


def test_parking_fee_fills_only_when_parking_text_is_empty():
    from app.places import parking_from_fee

    assert parking_from_fee("무료") == (True, "무료")
    assert parking_from_fee("최초 30분 1,000원") == (True, "요금 최초 30분 1,000원")
    assert parking_from_fee("없음") == parking_from_fee("") == parking_from_fee(None) == (None, None)

    def row(text, fee):
        return _row(("p1", "기념관", 33.5, 126.5, "문화시설", "indoor", None, [], [], [], None, None, None,
                     [], None, text, None, fee, None))

    assert row(None, "무료").parking is True
    assert row("불가능", "무료").parking is False
