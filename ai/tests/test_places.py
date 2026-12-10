from app.places import _row, https


def test_https_upgrades_http_only():
    assert https("http://tong.visitkorea.or.kr/a.jpg") == "https://tong.visitkorea.or.kr/a.jpg"
    assert https("https://tong.visitkorea.or.kr/a.jpg") == "https://tong.visitkorea.or.kr/a.jpg"
    assert https(None) is None
    assert https("") is None


def test_row_carries_image_url():
    base = ("p1", "카페", 33.2, 126.3, "음식점", "indoor", None, [], [], [], None, None, None, [])
    assert _row(base + ("http://tong.visitkorea.or.kr/a.jpg",)).image_url == "https://tong.visitkorea.or.kr/a.jpg"
    assert _row(base + (None,)).image_url is None
