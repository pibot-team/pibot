"""이미 파싱해 둔 영업시간에 브레이크타임만 붙인다. 다른 칸은 건드리지 않는다.

    cd ai && python ../data/scripts/add_breaks.py --dry-run
    cd ai && python ../data/scripts/add_breaks.py

브레이크타임을 넣기 전에 LLM 으로 파싱한 곳을 위한 것이다. 새로 파싱하는 곳은 parse_places.py 가 브레이크타임까지 뽑는다.
원문을 규칙 파서로 읽어서 나온 브레이크타임을, 그 시간을 품는 영업시간 규칙에 붙인다.
규칙 파서도 기간·요일을 나눠 읽었으면 같은 기간·요일 규칙에만 붙인다. 여러 번 돌려도 결과가 같다.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai"))

import psycopg
from psycopg.types.json import Jsonb

from app.config import settings
from app.hours import rules
from app.hours.model import Break, Hours

FIND = r"""
SELECT id, name, hours_text, hours FROM places
WHERE hours_text ~* '(브레이크|휴게|준비\s*시간|break)' AND hours->>'status' = 'known'
ORDER BY id
"""


# 규칙으로 못 읽는 원문은 직접 본 값. 이름: [(시작, 끝)]
MANUAL = {
    "513텐동": [("15:30", "17:00")],  # 원문 "15:3-~17:00" 오타
    "커뮤니테이블": [("16:00", "17:00")],  # ※ 안내에 "수~일 준비시간". 월~화는 16:00에 닫아서 안 붙는다
}


def inside(rule, pause) -> bool:
    if rule.close <= rule.open:  # 자정을 넘기는 영업은 낮 쪽만 본다
        return rule.open <= pause.start
    return rule.open <= pause.start and pause.end <= rule.close


def main(dry_run: bool) -> None:
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute(FIND).fetchall()
        added, missed = 0, []
        for pid, name, text, hours_json in rows:
            parsed, _ = rules.parse_hours(text)
            manual = [Break(start=s, end=e) for s, e in MANUAL.get(name, [])]
            pauses = list(manual)
            for b in (b for r in parsed.rules for b in r.breaks):
                if b not in pauses:
                    pauses.append(b)
            hours = Hours.model_validate(hours_json)
            for r in hours.rules:
                # 같은 기간·요일 규칙이 규칙 파서에도 있으면 그 규칙의 브레이크타임만 (평일만 쉬는 곳 같은 경우)
                same = [p for p in parsed.rules if (p.months, p.weekdays) == (r.months, r.weekdays)]
                mine = [b for p in same for b in p.breaks] + manual if same and len(parsed.rules) > 1 else pauses
                r.breaks = [b for b in pauses if b in mine and inside(r, b)]
            if not any(r.breaks for r in hours.rules):
                missed.append(name)
                continue
            added += 1
            if not dry_run:
                conn.execute("UPDATE places SET hours = %s WHERE id = %s",
                             (Jsonb(hours.model_dump(mode="json")), pid))
    print(f"브레이크타임 문구 있는 곳 {len(rows)}곳, 붙인 곳 {added}곳")
    if missed:
        print("못 붙인 곳:", ", ".join(missed))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="DB에 쓰지 않고 개수만 센다")
    main(ap.parse_args().dry_run)
