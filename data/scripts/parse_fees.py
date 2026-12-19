"""places 의 입장료 원문(fee_text)을 정리해서 fee, fee_note 를 채운다.

    cd ai && python ../data/scripts/parse_fees.py --limit 20   # 시험. 결과만 보여 주고 안 넣는다
    cd ai && python ../data/scripts/parse_fees.py              # 아직 안 한 곳만
    cd ai && python ../data/scripts/parse_fees.py --all        # 전부 다시

'무료' 한마디면 규칙으로, 나머지는 Claude Haiku 5.5 로. 실패한 곳은 비워 두고 다음에 다시 한다.
쓴 돈이 --max-dollars 를 넘으면 더 부르지 않는다.
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ai"))

import psycopg

from app.config import settings
from app.fees import MODEL, ask, rule_parse, to_fee

# 100만 토큰당 달러 (입력, 출력)
PRICE = (0.10, 0.50)
BATCH = 20


def one(row: tuple) -> dict | None:
    pid, _, text = row
    try:
        out, usage = ask(text)
    except Exception as e:  # noqa: BLE001
        print(f"  ! {pid} {type(e).__name__}")
        return None
    fee = to_fee(out, text)
    return {"id": pid, "fee": fee.won, "note": fee.note, "by": MODEL, "kind": out.kind,
            "dollars": (usage["input"] * PRICE[0] + usage["output"] * PRICE[1]) / 1e6}


def main(redo: bool, limit: int | None, max_dollars: float):
    with psycopg.connect(settings.database_url) as conn:
        rows = conn.execute("SELECT id, name, fee_text FROM places WHERE fee_text IS NOT NULL"
                            + ("" if redo else " AND fee_parsed_by IS NULL") + " ORDER BY id").fetchall()
        easy = [(r, f) for r in rows if (f := rule_parse(r[2]))]
        hard = [r for r in rows if not rule_parse(r[2])][:limit]
        print(f"{len(rows)}곳 중 규칙 {len(easy)}곳, {MODEL} {len(hard)}곳")
        results, spent = [], 0.0
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(hard), BATCH):
                if spent >= max_dollars:
                    print(f"상한 ${max_dollars} 넘어 멈춤. 남은 곳 {len(hard) - i}")
                    break
                got = [r for r in pool.map(one, hard[i:i + BATCH]) if r]
                results += got
                spent += sum(r["dollars"] for r in got)
        if limit:
            names = {r[0]: r for r in rows}
            for r in results:
                print(f"- {names[r['id']][1]} | {r['kind']} | {r['fee']} | {r['note']}")
        else:
            results += [{"id": r[0], "fee": f.won, "note": f.note, "by": "rules"} for r, f in easy]
            for r in results:
                conn.execute("UPDATE places SET fee = %(fee)s, fee_note = %(note)s, fee_parsed_by = %(by)s"
                             " WHERE id = %(id)s", r)
        print(f"{'시험만 함' if limit else '저장 완료'} {len(results)}곳, 약 ${spent:.4f}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--all", action="store_true", help="이미 정리한 곳도 다시")
    p.add_argument("--limit", type=int, help="LLM 으로 이 곳 수만 시험하고 안 넣는다")
    p.add_argument("--max-dollars", type=float, default=0.2)
    a = p.parse_args()
    main(a.all, a.limit, a.max_dollars)
