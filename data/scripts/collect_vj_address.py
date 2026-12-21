"""비짓제주 장소에 주소를 붙인다. 이름이 같은데 좌표가 멀리 찍힌 중복을 주소로 찾기 위해서다.

    cd ai && python ../data/scripts/collect_vj_address.py

data/raw/visitjeju.json 의 각 장소에 address(도로명, 없으면 지번)와 jibun(지번) 칸을 더한다.
다른 칸은 건드리지 않는다. 다음은 build_places.py
"""

import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai"))

from app.config import settings

URL = "https://api.visitjeju.net/vsjApi/contents/searchList"
FILE = Path(__file__).resolve().parents[1] / "raw" / "visitjeju.json"
CATEGORIES = ("c1", "c2", "c4")  # 관광지, 쇼핑, 음식점


def get_page(category: str, page: int) -> dict:
    params = {"apiKey": settings.visitjeju_api_key, "locale": "kr", "category": category, "page": page}
    for _ in range(3):
        try:
            return httpx.get(URL, params=params, timeout=40).json()
        except Exception as e:  # noqa: BLE001  주소에 키가 들어 있어 예외 내용은 찍지 않는다
            print(f"다시 시도: {type(e).__name__}")
            time.sleep(3)
    raise SystemExit("비짓제주 응답이 없어 멈춤")


def main() -> None:
    address, jibun = {}, {}
    for category in CATEGORIES:
        page, pages = 1, 1
        while page <= pages:
            data = get_page(category, page)
            pages = int(data.get("pageCount") or 1)
            for item in data.get("items") or []:
                road, lot = (item.get("roadaddress") or "").strip(), (item.get("address") or "").strip()
                address[item["contentsid"]] = road or lot or None
                jibun[item["contentsid"]] = lot or None
            page += 1
    places = json.loads(FILE.read_text(encoding="utf-8"))
    for p in places:
        p["address"] = address.get(p["id"])
        p["jibun"] = jibun.get(p["id"])
    FILE.write_text(json.dumps(places, ensure_ascii=False), encoding="utf-8")
    print(f"{len(places)}곳 중 주소 붙은 곳 {sum(bool(p['address']) for p in places)}")


if __name__ == "__main__":
    main()
