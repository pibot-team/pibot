from app.places import _row, https


def test_https_upgrades_http_only():
    assert https("http://tong.visitkorea.or.kr/a.jpg") == "https://tong.visitkorea.or.kr/a.jpg"
    assert https("https://tong.visitkorea.or.kr/a.jpg") == "https://tong.visitkorea.or.kr/a.jpg"
    assert https(None) is None
    assert https("") is None


def test_row_carries_image_url():
    base = ("p1", "카페", 33.2, 126.3, "음식점", "indoor", None, [], [], [], None, None, None, [])
    tail = (None, None)
    assert _row(base + ("http://tong.visitkorea.or.kr/a.jpg",) + tail).image_url == "https://tong.visitkorea.or.kr/a.jpg"
    assert _row(base + (None,) + tail).image_url is None


def test_parse_parking():
    from app.places import parse_parking

    assert parse_parking("가능") == (True, None)
    assert parse_parking("불가능") == (False, None)
    assert parse_parking("가능요금 (무료)") == (True, "요금 (무료)")
    assert parse_parking("가능(소형 40대 / 대형 6대)") == (True, "소형 40대 / 대형 6대")
    assert parse_parking("협소함") == (None, None)
    assert parse_parking(None) == (None, None)


def test_row_splits_glued_tags_and_reads_parking():
    p = _row(("p1", "오늘의바다", 33.2, 126.5, "음식점", "indoor", None, [], [], [], None, None, None,
              ["오늘의바다，서귀포카페，오션뷰카페"], None, "가능(무료)", "제주 서귀포시 1"))
    assert not p.access_check
    assert p.tags == ["오늘의바다", "서귀포카페", "오션뷰카페"]
    assert p.parking is True and p.parking_note == "무료"
