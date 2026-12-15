"""TourAPI 에서 바뀐 장소만 다시 받는다. 목록의 수정 시각(modifiedtime)으로 판단한다.

    cd ai && python ../data/scripts/sync_tourapi.py --dry-run   # 목록만 받아서 바뀐 곳을 센다
    cd ai && python ../data/scripts/sync_tourapi.py --max 400

목록은 종류별로 새로 받는다 (20번 남짓). 새 곳과 수정 시각이 바뀐 곳만
영업시간·주차 원문(intro), 소개글(overview), 관광지 입장료(info)를 다시 받는다 (한 곳에 최대 3번).
한도에 걸리거나 --max 를 넘으면 받은 데까지 저장하고 멈춘다. 다시 돌리면 남은 곳만 이어서 받는다.
바뀐 곳이 없으면 파일을 건드리지 않는다. 목록에서 없어진 곳은 지우지 않고 알리기만 한다.

남은 곳이 0 이 되면: build_places.py → parse_places.py → parse_fees.py → reindex_places.py
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai"))

from app.tools.tourapi import (
    CONTENT_TYPES,
    JEJU_LDONG_REGN_CD,
    area_based_list,
    clean_text,
    detail_common,
    detail_info,
    detail_intro,
    items_of,
)

RAW = Path(__file__).resolve().parents[1] / "raw"
LIST, INTRO = RAW / "tour_list.json", RAW / "tour_intro.json"
INFO = RAW / "tour_info.json"
NEED, OVERVIEW = RAW / "tour_need_overview.json", RAW / "tour_overview.json"
# 다 받기 전에 멈췄을 때 남은 곳 (contentid 목록). 다 받으면 지운다
PENDING = RAW / "tour_sync_pending.json"


def diff(old: list[dict], new: list[dict]) -> tuple[list[str], list[str], list[str]]:
    """(새 곳, 바뀐 곳, 없어진 곳) contentid."""
    before = {i["contentid"]: i.get("modifiedtime") for i in old}
    after = {i["contentid"]: i.get("modifiedtime") for i in new}
    added = [c for c in after if c not in before]
    changed = [c for c in after if c in before and after[c] != before[c]]
    removed = [c for c in before if c not in after]
    return added, changed, removed


async def fetch_list() -> list[dict]:
    items = []
    for type_id in CONTENT_TYPES:
        page = 1
        while batch := items_of(await area_based_list(JEJU_LDONG_REGN_CD, page, 100, type_id)):
            items += batch
            page += 1
    return items


def read(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


async def main(dry_run: bool, max_places: int) -> None:
    old = read(LIST, [])
    pending = read(PENDING, None)

    if pending is None:
        new = await fetch_list()
        if not new:
            raise SystemExit("목록을 못 받았다 (한도 또는 장애). 파일은 그대로 둔다")
        added, changed, removed = diff(old, new)
        names = {i["contentid"]: i["title"] for i in old}
        print(f"목록 {len(old)} → {len(new)}곳: 새 곳 {len(added)}, 바뀐 곳 {len(changed)}, 없어진 곳 {len(removed)}")
        if removed:
            print("  없어진 곳 (DB 에서는 안 지움):", ", ".join(names[c] for c in removed[:20]))
        if dry_run or not (added or changed or removed):
            return
        need = read(NEED, [])
        # 새 곳은 비짓제주와 짝이 될지 아직 모르니 소개글도 받아 둔다
        write(NEED, need + [c for c in added if c not in need])
        write(LIST, new)
        pending = added + changed
        write(PENDING, pending)
    elif dry_run:
        print(f"지난번에 다 못 받은 곳 {len(pending)}곳")
        return
    else:
        new = old
        print(f"지난번에 다 못 받은 곳 {len(pending)}곳부터 이어서")

    types = {i["contentid"]: int(i["contenttypeid"]) for i in new}
    need = set(read(NEED, []))
    intros, overviews, infos = read(INTRO, {}), read(OVERVIEW, {}), read(INFO, {})
    done: list[str] = []
    sem = asyncio.Semaphore(4)

    async def one(cid: str) -> None:
        async with sem:
            if cid in types:
                got = items_of(await detail_intro(cid, types[cid]))
                intros[cid] = got[0] if got else None
                if types[cid] == 12:
                    infos[cid] = await detail_info(cid, 12)
                if cid in need:
                    got = items_of(await detail_common(cid))
                    overviews[cid] = clean_text(got[0].get("overview")) if got else None
            done.append(cid)

    try:
        await asyncio.gather(*(one(c) for c in pending[:max_places]))
    except Exception as e:  # noqa: BLE001 - 한도 초과 등은 받은 데까지 저장하고 멈춘다
        print(f"멈춤: {type(e).__name__} {str(e)[:100]}")
    write(INTRO, intros)
    write(OVERVIEW, overviews)
    write(INFO, infos)
    left = [c for c in pending if c not in set(done)]
    if left:
        write(PENDING, left)
        print(f"이번에 {len(done)}곳 받음, 남은 곳 {len(left)}곳. 다시 돌리면 이어서 받는다")
    else:
        PENDING.unlink(missing_ok=True)
        print(f"이번에 {len(done)}곳 받음, 다 받음. 이제 build_places.py → parse_places.py → parse_fees.py → reindex_places.py")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="목록만 받아서 바뀐 곳을 센다. 파일은 안 바꾼다")
    ap.add_argument("--max", type=int, default=400, help="이번에 다시 받을 최대 곳 수 (한 곳에 최대 3번 호출)")
    args = ap.parse_args()
    asyncio.run(main(args.dry_run, args.max))
