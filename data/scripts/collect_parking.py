"""전국주차장정보표준데이터에서 제주 공영주차장을 받아 parking_lots 테이블에 넣는다.

    cd ai && python ../data/scripts/collect_parking.py --dry-run
    cd ai && python ../data/scripts/collect_parking.py

공공데이터포털에서 "전국주차장정보표준데이터" 활용신청이 필요하다 (DATA_GO_KR_KEY).
원본은 data/raw/parking.json 에 남긴다. 좌표가 없는 곳은 넣지 않는다.
전체 건수를 다 받았을 때만 테이블을 통째로 바꾼다.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai"))

import httpx
import psycopg
from psycopg.types.json import Jsonb

from app.config import settings
from app.parking import lot_row

URL = "https://api.data.go.kr/openapi/tn_pubr_prkplce_info_api"
CITIES = ("제주특별자치도 제주시", "제주특별자치도 서귀포시")
PAGE = 500
RAW = Path(__file__).resolve().parents[1] / "raw" / "parking.json"


def get(city: str, page: int, retries: int = 3) -> dict:
    params = {"serviceKey": settings.data_go_kr_key, "pageNo": page, "numOfRows": PAGE,
              "type": "json", "instt_nm": city}
    for attempt in range(retries):
        try:
            res = httpx.get(URL, params=params, timeout=60)
        except httpx.TransportError as e:
            # 주소에 키가 들어 있어 예외 내용은 찍지 않는다
            if attempt == retries - 1:
                sys.exit(f"{city} {page}쪽 연결 실패: {type(e).__name__}")
            time.sleep(2 * (attempt + 1))
            continue
        if res.status_code != 200:
            sys.exit(f"{city} {page}쪽 응답 {res.status_code}")
        body = res.json()
        if body["header"]["resultCode"] != "00":
            sys.exit(f"{city} {page}쪽 {body['header']['resultMsg']}")
        return body["body"]


def fetch(city: str) -> list[dict]:
    items, page = [], 1
    while True:
        body = get(city, page)
        got = body["items"]["item"]
        items += got if isinstance(got, list) else [got]
        if len(items) >= int(body["totalCount"]) or not got:
            break
        page += 1
    if len(items) != int(body["totalCount"]):
        sys.exit(f"{city} {body['totalCount']}곳 중 {len(items)}곳만 받음. 넣지 않음")
    return items


def main(dry_run: bool) -> None:
    items = [it for city in CITIES for it in fetch(city)]
    RAW.parent.mkdir(parents=True, exist_ok=True)
    RAW.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    rows = [r for it in items if (r := lot_row(it))]
    print(f"받은 곳 {len(items)}, 좌표 없어 뺀 곳 {len(items) - len(rows)}, 넣을 곳 {len(rows)}")
    if dry_run:
        return
    columns = list(rows[0])
    with psycopg.connect(settings.database_url) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM parking_lots")
        cur.executemany(
            f"INSERT INTO parking_lots ({', '.join(columns)}) VALUES ({', '.join(f'%({c})s' for c in columns)})",
            [r | {"raw": Jsonb(r["raw"])} for r in rows])
    print("저장 완료")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="DB에 넣지 않고 개수만 센다")
    main(parser.parse_args().dry_run)
