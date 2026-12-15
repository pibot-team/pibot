"""제주 TourAPI 관광지의 반복 정보(입장료, 주차요금 등) 원문을 받는다.
하루 한도에 걸리면 저장하고 멈춘다. 다시 돌리면 이어서 받는다.

    cd ai && python ../data/scripts/collect_info.py --max 900

결과는 data/raw/tour_info.json (git에는 안 올라감). 다음은 build_places.py → parse_fees.py
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai"))

from app.tools.tourapi import detail_info

RAW = Path(__file__).resolve().parents[1] / "raw"
LIST, INFO = RAW / "tour_list.json", RAW / "tour_info.json"


async def main(max_calls: int):
    sights = [i["contentid"] for i in json.loads(LIST.read_text(encoding="utf-8")) if int(i["contenttypeid"]) == 12]
    done = json.loads(INFO.read_text(encoding="utf-8")) if INFO.exists() else {}
    todo = [c for c in sights if c not in done][:max_calls]
    sem = asyncio.Semaphore(4)

    async def one(cid: str):
        async with sem:
            done[cid] = await detail_info(cid, 12)

    try:
        await asyncio.gather(*(one(c) for c in todo))
    except Exception as e:  # noqa: BLE001  주소에 키가 들어 있어 예외 내용은 찍지 않는다
        print(f"멈춤: {type(e).__name__}")
    INFO.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
    print(f"{len(done)}/{len(sights)}곳 저장, 입장료 있는 곳 {sum('입장료' in v for v in done.values())}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=900)
    asyncio.run(main(ap.parse_args().max))
