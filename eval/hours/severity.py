"""영업시간 파서가 틀린 곳을 치명적·가벼움으로 나눈다 (P1-1).

    cd ai && python ../eval/hours/severity.py                 # 운영 방식(Claude Haiku)
    cd ai && python ../eval/hours/severity.py --method rules

정답과 예측을 2026년 하루하루에 대 보고, 그날 여행자에게 무슨 일이 생기는지로 나눈다.
- 치명적: 예측대로 가면 문이 닫혀 있다. 정답은 쉬는 날인데 연다고 함, 실제보다 30분 이상 일찍 연다고 함,
  30분 이상 늦게 닫는다고 함(입장 마감 포함), 정답은 모르는데 시간을 지어냄
- 가벼움: 가도 문은 열려 있다. 실제보다 짧게 잡음, 30분 미만 차이, 안내 유형만 다름
- 모름으로 둠: 예측이 미확인이면 일정에서 경고가 뜨므로 치명적으로 세지 않는다

runs/test_<method>.json 은 run_eval.py 가 만든 예측 (레포 밖 로컬 파일).
"""

import argparse
import csv
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from run_eval import compare, gold

from app.hours.calendar import closure_on, hours_on
from app.hours.model import ParsedPlace

MARGIN = 30  # 분. 이보다 작은 차이는 가벼움
DAYS = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(365)]


def minutes(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def window(p: ParsedPlace, day: dt.date):
    """그날 (열림, 닫힘) 분. 쉬면 False, 모르면 None"""
    if closure_on(p.closures.weekly, p.closures.other, day):
        return False
    h = hours_on(p.hours, day)
    if h is None or h is False:
        return h
    close = minutes(h.last_entry or h.close)
    opened = minutes(h.open)
    if close <= opened:  # 자정 넘김
        close += 24 * 60
    return opened, close


def judge(pred: ParsedPlace, ans: ParsedPlace) -> tuple[str, str]:
    """(등급, 이유). 등급: ok / minor / fatal / unknown"""
    reasons = Counter()
    for day in DAYS:
        w_pred, w_ans = window(pred, day), window(ans, day)
        if w_pred is None:
            continue
        if w_ans is None:
            reasons["정답은 모르는데 시간을 정함"] += 1
        elif w_ans is False and w_pred is not False:
            reasons["쉬는 날을 연다고 함"] += 1
        elif w_pred is False or w_ans is False:
            continue  # 여는 날을 쉰다고 함: 안 가게 될 뿐
        else:
            if w_ans[0] - w_pred[0] >= MARGIN:
                reasons["실제보다 일찍 연다고 함"] += 1
            if w_pred[1] - w_ans[1] >= MARGIN:
                reasons["실제보다 늦게 닫는다고 함"] += 1
    if reasons:
        top, n = reasons.most_common(1)[0]
        return "fatal", f"{top} ({n}일)"
    if all(compare(pred, ans).values()):
        return "ok", ""
    if pred.hours.status == "unknown" and ans.hours.status != "unknown":
        return "unknown", "아는 시간을 미확인으로 둠"
    wrong = [k for k, ok in compare(pred, ans).items() if not ok]
    return "minor", "·".join(wrong)


def main(method: str):
    with open(HERE / "labels_test.csv") as f:
        rows = list(csv.DictReader(f))
    preds = json.loads((HERE / "runs" / f"test_{method}.json").read_text())
    grades, reasons = Counter(), Counter()
    fatal = []
    for row in rows:
        pred = ParsedPlace.model_validate(preds[row["id"]])
        grade, why = judge(pred, gold(row))
        grades[grade] += 1
        if grade in ("fatal", "minor"):
            reasons[(grade, why.split(" (")[0])] += 1
        if grade == "fatal":
            fatal.append((row["id"], why))
    n = len(rows)
    print(f"{method}  {n}곳")
    for g, label in [("ok", "맞음"), ("minor", "가벼움"), ("unknown", "미확인으로 둠"), ("fatal", "치명적")]:
        print(f"  {label:<10}{grades[g]:>4}곳  {grades[g] / n:.0%}")
    print("  이유:")
    for (g, why), c in reasons.most_common():
        print(f"    {'치명적' if g == 'fatal' else '가벼움'}  {why}  {c}곳")
    for pid, why in fatal:
        print(f"    {pid}  {why}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--method", default="llm_claude")
    main(p.parse_args().method)
