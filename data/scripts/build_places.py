"""TourAPI 와 비짓제주 장소를 합쳐서 places 테이블에 넣는다.

    cd ai && python ../data/scripts/build_places.py --dry-run
    cd ai && python ../data/scripts/build_places.py

필요한 파일 (data/raw/): tour_list.json, tour_intro.json, tour_overview.json, visitjeju.json
비짓제주 주소는 collect_vj_address.py 로 붙여 둔다.
입장료는 tour_info.json (collect_info.py). 없으면 비워 두지 않고 멈춘다
같은 장소는 이름이 같거나 한쪽이 다른 쪽에 들어가고, 거리 150m 이내, 종류가 맞을 때로 본다.
비짓제주 좌표가 틀린 곳이 있어서, 이름이 똑같고 주소(도로명+번호나 동리+번지)가 겹치면 거리와 상관없이 같은 곳으로 본다.
좌표는 TourAPI 것을 쓴다. 전에 따로 넣었던 비짓제주 장소가 합쳐지면 그 행은 지운다.
규칙으로 못 찾는 쌍과 뺄 비짓제주 장소는 사람이 보고 data/manual_merge.json 에 적어 두고, 그 목록을 먼저 따른다.
합친 장소는 TourAPI 의 영업시간·주차 등에 비짓제주 소개글·태그를 붙인다.
이미 있는 장소는 덮어쓴다. id 는 DB 가 붙이고, 파싱해 둔 영업시간 칸은 건드리지 않는다.
영업시간·휴무 원문이 바뀐 곳은 parsed_by 를 비워서 parse_places.py 가 다시 파싱하게 한다.
입장료 원문이 바뀐 곳은 정리한 값을 지워서 parse_fees.py 가 다시 정리하게 한다.
여러 번 돌려도 결과가 같다.
"""

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai"))

import psycopg
from psycopg.types.json import Jsonb

from app.config import settings
from app.tools.tourapi import place_row

RAW = Path(__file__).resolve().parents[1] / "raw"
MANUAL = json.loads((RAW.parent / "manual_merge.json").read_text(encoding="utf-8"))
MAX_DIST_M = 150
# 비짓제주 종류 -> 같은 곳으로 볼 수 있는 TourAPI contenttypeid
SAME_KIND = {"음식점": {39}, "쇼핑": {38}, "관광지": {12, 14, 28}}

TOUR_COLUMNS = [
    "tourapi_id", "visitjeju_id", "name", "category", "cat3", "lat", "lng", "address", "phone",
    "image_url", "overview", "hours_text", "rest_text", "parking_text", "fee_text",
    "visitjeju_tags", "visitjeju_intro", "raw", "source_modified_at",
]
VJ_COLUMNS = [
    "visitjeju_id", "name", "category", "lat", "lng", "address", "overview", "visitjeju_tags",
    "visitjeju_intro", "raw",
]


REPARSE = """
    parsed_by = CASE WHEN places.hours_text IS DISTINCT FROM EXCLUDED.hours_text
                       OR places.rest_text IS DISTINCT FROM EXCLUDED.rest_text
                     THEN NULL ELSE places.parsed_by END,
    fee_parsed_by = CASE WHEN places.fee_text IS DISTINCT FROM EXCLUDED.fee_text
                         THEN NULL ELSE places.fee_parsed_by END,
    fee = CASE WHEN places.fee_text IS DISTINCT FROM EXCLUDED.fee_text THEN NULL ELSE places.fee END,
    fee_note = CASE WHEN places.fee_text IS DISTINCT FROM EXCLUDED.fee_text THEN NULL ELSE places.fee_note END,"""


def upsert_sql(columns: list[str], key: str) -> str:
    reparse = REPARSE if "hours_text" in columns else ""
    return f"""
INSERT INTO places ({", ".join(columns)})
VALUES ({", ".join(f"%({c})s" for c in columns)})
ON CONFLICT ({key}) DO UPDATE SET{reparse}
    {", ".join(f"{c} = EXCLUDED.{c}" for c in columns if c != key)},
    updated_at = now()
"""


def norm(s: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", s.lower())


def addr_keys(addr: str | None) -> set[str]:
    """주소에서 "OO로 12", "OO리 345-6" 같은 조각만 뽑는다. 표기가 달라도 같은 곳을 찾으려고."""
    if not addr:
        return set()
    keys = set()
    for road, num in re.findall(r"([가-힣0-9·.]+(?:로|길))\s*(\d+(?:-\d+)?)(?!\d*(?:번길|길))", addr):
        keys.add(f"{road} {num}")
    for town, num in re.findall(r"([가-힣0-9]+(?:동|리))\s*(산?\s*\d+(?:-\d+)?)(?![\d층호])", addr):
        keys.add(f"{town} {num.replace(' ', '')}")
    return keys


def meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    dy = (a[0] - b[0]) * 111000
    dx = (a[1] - b[1]) * 111000 * math.cos(math.radians(33.4))
    return math.hypot(dx, dy)


def match(tour: list[dict], vj: list[dict]) -> dict[str, str]:
    """TourAPI id -> 비짓제주 id. 한쪽에 하나씩만 짝지어서 사람이 정한 것, 가까운 것 순으로 정한다."""
    tour_ids, vj_ids = {t["contentid"] for t in tour}, {v["id"] for v in vj}
    pairs = [
        (-1, 0.0, m["tourapi_id"], m["visitjeju_id"])
        for m in MANUAL["merge"]
        if m["tourapi_id"] in tour_ids and m["visitjeju_id"] in vj_ids
    ]
    grid = defaultdict(list)
    for t in tour:
        lat, lng = float(t["mapy"]), float(t["mapx"])
        grid[int(lat / 0.005), int(lng / 0.005)].append((t, lat, lng))

    for v in vj:
        kx, ky = int(v["lat"] / 0.005), int(v["lng"] / 0.005)
        nv = norm(v["name"])
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for t, lat, lng in grid.get((kx + dx, ky + dy), []):
                    if int(t["contenttypeid"]) not in SAME_KIND[v["category"]]:
                        continue
                    dist = meters((v["lat"], v["lng"]), (lat, lng))
                    if dist > MAX_DIST_M:
                        continue
                    nt = norm(t["title"])
                    exact = nt == nv
                    similar = min(len(nt), len(nv)) >= 3 and (nt in nv or nv in nt)
                    if exact or similar:
                        pairs.append((0 if exact else 1, dist, t["contentid"], v["id"]))

    # 좌표가 멀어도 이름이 똑같고 주소가 겹치면 같은 곳. 카페가 관광지로 올라 있기도 해서 종류는 안 본다
    by_name = defaultdict(list)
    for t in tour:
        by_name[norm(t["title"].replace("(제주)", ""))].append(t)
    for v in vj:
        vkeys = addr_keys(v.get("address")) | addr_keys(v.get("jibun"))
        for t in by_name.get(norm(v["name"]), []) if vkeys else []:
            tkeys = addr_keys(" ".join(filter(None, [t.get("addr1"), t.get("addr2")])))
            if vkeys & tkeys:
                dist = meters((v["lat"], v["lng"]), (float(t["mapy"]), float(t["mapx"])))
                pairs.append((2, dist, t["contentid"], v["id"]))

    linked, used_vj = {}, set()
    for _, _, tour_id, vj_id in sorted(pairs):
        if tour_id not in linked and vj_id not in used_vj:
            linked[tour_id] = vj_id
            used_vj.add(vj_id)
    return linked


def tags_of(v: dict | None) -> list[str]:
    return [x.strip() for x in v["tag"].split(",") if x.strip()] if v and v.get("tag") else []


def build_rows() -> tuple[list[dict], list[dict], list[str]]:
    tour = json.loads((RAW / "tour_list.json").read_text(encoding="utf-8"))
    intros = json.loads((RAW / "tour_intro.json").read_text(encoding="utf-8"))
    overviews = json.loads((RAW / "tour_overview.json").read_text(encoding="utf-8"))
    infos = json.loads((RAW / "tour_info.json").read_text(encoding="utf-8"))
    vj_all = json.loads((RAW / "visitjeju.json").read_text(encoding="utf-8"))
    # 좌표가 없으면 이동시간을 못 구하고 칸도 NOT NULL 이라 넣지 않는다.
    # 0,0 으로 온 곳도 있다. 다만 주소로는 TourAPI 장소와 합칠 수 있어서 짝 찾기에는 쓴다
    vj = [v for v in vj_all if v["lat"] is not None and v["lng"] is not None]
    no_coord = [v["id"] for v in vj_all if not v["lat"] or not v["lng"]]
    no_coord += [d["visitjeju_id"] for d in MANUAL["drop"]]
    vj_by_id = {v["id"]: v for v in vj}
    linked = match(tour, vj)

    tour_rows = []
    for item in tour:
        cid = item["contentid"]
        v = vj_by_id.get(linked.get(cid))
        row = place_row(item, {"overview": overviews.get(cid)}, intros.get(cid), infos.get(cid))
        row["overview"] = row["overview"] or (v["intro"] if v else None)
        row["visitjeju_id"] = v["id"] if v else None
        row["visitjeju_tags"] = tags_of(v)
        row["visitjeju_intro"] = v["intro"] if v else None
        if v:
            row["raw"] = row["raw"] | {"visitjeju": v}
        tour_rows.append(row)

    only = set(vj_by_id) - set(linked.values())
    vj_rows = [
        {
            "visitjeju_id": v["id"], "name": v["name"], "category": v["category"],
            "lat": v["lat"], "lng": v["lng"], "address": v.get("address"), "overview": v["intro"],
            "visitjeju_tags": tags_of(v), "visitjeju_intro": v["intro"],
            "raw": {"visitjeju": v},
        }
        for v in vj if v["id"] in only and v["id"] not in no_coord
    ]
    return tour_rows, vj_rows, no_coord


def main(dry_run: bool) -> None:
    tour_rows, vj_rows, no_coord = build_rows()
    merged = sum(1 for r in tour_rows if r["visitjeju_id"])
    print(f"TourAPI {len(tour_rows)}곳 (비짓제주와 합침 {merged}곳), 비짓제주만 {len(vj_rows)}곳, 좌표 없거나 목록에서 뺀 곳 {len(no_coord)}곳")
    if dry_run:
        return
    linked_vj = [r["visitjeju_id"] for r in tour_rows if r["visitjeju_id"]]
    with psycopg.connect(settings.database_url) as conn:
        # 따로 있던 비짓제주 행이 TourAPI 장소에 합쳐졌으면 지운다 (visitjeju_id 가 겹치지 않게 먼저)
        gone = conn.execute(
            "DELETE FROM places WHERE tourapi_id IS NULL AND visitjeju_id = ANY(%s) RETURNING id", (linked_vj,)
        ).fetchall()
        print(f"합쳐져서 지운 비짓제주 행 {len(gone)}곳")
        gone = conn.execute(
            "DELETE FROM places WHERE tourapi_id IS NULL AND visitjeju_id = ANY(%s) RETURNING name", (no_coord,)
        ).fetchall()
        print(f"좌표가 없거나 목록에서 뺀 비짓제주 행 {len(gone)}곳 {[r[0] for r in gone]}")
        for row in tour_rows:
            conn.execute(upsert_sql(TOUR_COLUMNS, "tourapi_id"), row | {"raw": Jsonb(row["raw"])})
        for row in vj_rows:
            conn.execute(upsert_sql(VJ_COLUMNS, "visitjeju_id"), row | {"raw": Jsonb(row["raw"])})
    print("저장 완료")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="DB에 넣지 않고 개수만 센다")
    main(parser.parse_args().dry_run)
