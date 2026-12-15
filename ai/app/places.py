"""에이전트가 쓸 장소 목록. DB 가 있으면 places 테이블, 없으면 샘플."""

import re
from functools import cache

from app.config import settings
from app.hours.model import Hours, Notice
from app.sample import load_places
from app.schemas.itinerary import Place

COLUMNS = ["id", "name", "lat", "lng", "category", "indoor", "hours", "closed_weekdays",
           "other_closures", "notices", "parking", "typical_stay_minutes", "fee", "visitjeju_tags", "image_url", "parking_text", "address"]
# 문화시설·레포츠는 주차 칸이 비어 있어도 주차 요금 칸에 값이 있는 곳이 있다
PARKING_FEE = "COALESCE(NULLIF(raw->'intro'->>'parkingfee', ''), raw->'intro'->>'parkingfeeleports')"
QUERY = f"SELECT {', '.join(COLUMNS)}, {PARKING_FEE}, fee_note FROM places"


def https(url: str | None) -> str | None:
    """앱은 http 이미지를 못 띄운다. 관광공사 이미지 서버는 https 도 같은 주소로 준다."""
    if not url:
        return None
    return "https://" + url[len("http://"):] if url.startswith("http://") else url


PARKING_YES = ("주차 가능", "주차가능", "가능", "있음")


def parse_parking(text: str | None) -> tuple[bool | None, str | None]:
    """관광공사 주차 원문 -> (주차 되나, 덧붙은 안내). '가능·있음'으로 시작하면 됨, '불가·없음'이면 안 됨, 나머지는 미확인."""
    if not text or not text.strip():
        return None, None
    text = " ".join(text.split())
    if text == "무료 주차":
        return True, "무료"
    for word in PARKING_YES:
        if text.startswith(word):
            note = text[len(word):].strip()
            if note.startswith("(") and note.endswith(")") and note.count("(") == 1:
                note = note[1:-1].strip()
            return True, note or None
    if "불가" in text or text == "없음":
        return False, None
    if "있음" in text:
        return True, None
    return None, None


def parking_from_fee(text: str | None) -> tuple[bool | None, str | None]:
    """주차 원문이 없을 때 주차 요금으로. 요금이 적혀 있으면 주차장이 있는 것으로 본다 (12/15)."""
    text = " ".join(re.sub(r"<[^>]+>", " ", text or "").split())
    if not text or text == "없음":
        return None, None
    return True, text if text == "무료" else f"요금 {text}"


def split_tags(tags) -> list[str]:
    # 비짓제주 태그 일부는 전각 쉼표(，)로 한 덩어리에 붙어 있다
    return [x.strip() for tag in tags for x in tag.split("，") if x.strip()]


# 산 번지 (예: '봉성리 산41'). 오름 한가운데 좌표라 차 길찾기가 도로를 못 찾을 수 있다
MOUNTAIN_LOT = re.compile(r"산\s*\d")


def needs_access_check(address: str | None, parking_text: str | None) -> bool:
    """산 번지이고 원문 주차가 '불가'면 입구·주차 확인 필요 (12/14, 괴오름 길 못 찾음 뒤). 좌표 보정은 베타 뒤."""
    return bool(address and MOUNTAIN_LOT.search(address) and parse_parking(parking_text)[0] is False)


def _row(r: tuple) -> Place:
    (pid, name, lat, lng, category, indoor, hours, weekly, other, notices,
     parking, stay, fee, tags, image_url, parking_text, address, parking_fee, fee_note) = r
    parsed, note = parse_parking(parking_text) if parking_text else parking_from_fee(parking_fee)
    return Place(
        id=pid, name=name, lat=lat, lng=lng, category=category, indoor=indoor,
        hours=Hours.model_validate(hours) if hours else None,
        closed_weekdays=list(weekly) if weekly is not None else None,
        other_closures=list(other), notices=[Notice.model_validate(n) for n in notices],
        parking=parking if parking is not None else parsed, parking_note=note,
        typical_stay_minutes=stay, fee=fee, fee_note=fee_note, tags=split_tags(tags), source="tourapi",
        image_url=https(image_url), access_check=needs_access_check(address, parking_text),
    )


@cache
def load_db_places() -> tuple[Place, ...] | None:
    """DB 에서 읽는다. 주소가 없거나 연결이 안 되면 None."""
    if not settings.database_url:
        return None
    try:
        import psycopg

        with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
            rows = conn.execute(QUERY).fetchall()
    except Exception:  # noqa: BLE001  DB 가 없어도 샘플로 돌아가게
        return None
    return tuple(_row(r) for r in rows) or None


def all_places() -> tuple[Place, ...]:
    return load_db_places() or load_places()
