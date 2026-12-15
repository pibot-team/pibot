"""근처 공영주차장. 장소 자체의 주차 여부(Place.parking)와 섞지 않고 따로 알려 준다."""

import math
import re
from dataclasses import dataclass
from functools import cache, lru_cache

from app.config import settings

RADIUS_M = 300
# 작은 곳과 길가(노상)는 자리가 없을 때가 많아 안내하지 않는다
MIN_SPACES = 5
# '아라일동 6120', '협재리 1603, 1604' 처럼 번지만 있는 이름
LOT_NUMBER = re.compile(r"(동|리|가)\s*산?\s*\d+(-\d+)?(\s|,|번지|$)")


@dataclass(frozen=True)
class Lot:
    name: str
    lat: float
    lng: float
    fee_type: str
    basic_minutes: int | None = None
    basic_charge: int | None = None


def _int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def lot_row(item: dict) -> dict | None:
    """표준데이터 한 줄 -> parking_lots 한 줄. 좌표가 없거나 제주 밖이면 None."""
    try:
        lat, lng = float(item["latitude"]), float(item["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (33 < lat < 34.1 and 126 < lng < 127.1):
        return None
    return {
        "id": item["prkplceNo"], "name": item["prkplceNm"].strip(), "lat": lat, "lng": lng,
        "address": item.get("rdnmadr") or item.get("lnmadr") or None,
        "kind": item["prkplceType"], "spaces": _int(item.get("prkcmprt")) or 0,
        "fee_type": item["parkingchrgeInfo"],
        "basic_minutes": _int(item.get("basicTime")) or None,
        "basic_charge": _int(item.get("basicCharge")) or None,
        "reference_date": item.get("referenceDate") or None, "raw": item,
    }


@cache
def load_lots() -> tuple[Lot, ...]:
    """안내할 공영주차장. DB 나 테이블이 없으면 빈 목록."""
    if not settings.database_url:
        return ()
    try:
        import psycopg

        with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
            rows = conn.execute(
                """SELECT name, lat, lng, fee_type, basic_minutes, basic_charge FROM parking_lots
                   WHERE kind <> '노상' AND spaces >= %s AND name NOT LIKE '%%버스전용%%'""",
                (MIN_SPACES,)).fetchall()
    except Exception:  # noqa: BLE001  없으면 안내만 빠진다
        return ()
    return tuple(Lot(*r) for r in rows)


def _meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    dy = (lat1 - lat2) * 111000
    dx = (lng1 - lng2) * 111000 * math.cos(math.radians(33.4))
    return math.hypot(dx, dy)


@lru_cache(maxsize=8192)
def nearest(lat: float, lng: float) -> tuple[Lot, int] | None:
    """직선거리 RADIUS_M 안에서 가장 가까운 곳과 거리(m)."""
    best = min(((_meters(lat, lng, lot.lat, lot.lng), lot) for lot in load_lots()),
               key=lambda x: x[0], default=None)
    return (best[1], round(best[0])) if best and best[0] <= RADIUS_M else None


def _name(lot: Lot) -> str:
    if LOT_NUMBER.search(lot.name):
        return "공영주차장"
    name = re.sub(r"\s*\(.*?\)", "", lot.name)
    return name if "주차" in name else f"{name} 공영주차장"


def _fee(lot: Lot) -> str:
    if lot.fee_type == "무료":
        return "무료"
    label = "유료" if lot.fee_type == "유료" else "시간대에 따라 유료"
    if lot.basic_minutes and lot.basic_charge:
        return f"{label}, 처음 {lot.basic_minutes}분 {lot.basic_charge:,}원"
    return label


def nearby_text(lat: float, lng: float) -> str | None:
    """'직선거리 약 120m에 공영주차장(무료)'. 없으면 None (주차장이 없다는 뜻은 아님)."""
    if not (found := nearest(lat, lng)):
        return None
    lot, meters = found
    return f"직선거리 약 {max(10, round(meters, -1))}m에 {_name(lot)}({_fee(lot)})"
