"""플래너 비교 (#14). LLM 단독 / 규칙 플래너 / LLM 플래너, 검사·수정 있음·없음.

    cd ai && python ../eval/baseline/run_planner.py plan --only t01,t07   # 프롬프트 다듬을 때
    cd ai && python ../eval/baseline/run_planner.py plan                  # 30건 (runs/planner 에 저장, 있으면 건너뜀)
    cd ai && python ../eval/baseline/run_planner.py score

- 이동시간은 카카오 (저장 안 함, 평가 하루 예산 안에서). 호출이 많아 새 구조로 다시 짜야 함
- 검사·수정 없음은 따로 돌리지 않고 같은 실행의 첫 검사 결과를 쓴다 (짝지은 비교)
- LLM 플래너는 3번, 규칙 플래너는 결과가 같아서 1번
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run_baseline as rb

from app.agent.graph import run_planning
from app.agent.select import LLMSelector, rule_select
from app.schemas import tools as t
from app.schemas.itinerary import Trip

MODEL = "claude-sonnet-5-5"
LATE_OK = 10  # 이 분 미만 지연은 오류로 안 셈 (주 지표)


PRICE = {"input": 2 / 1e6, "output": 10 / 1e6}  # Sonnet 5.5, 달러


def spent(out: Path) -> float:
    """이 폴더에 저장된 LLM 플래너 실행이 쓴 돈"""
    total = 0.0
    for path in (out / "llm").glob("*.json"):
        usage = json.loads(path.read_text())["llm"]["usage"]
        total += sum(usage[k] * PRICE[k] for k in PRICE)
    return total


def plan(requests: list[dict], places, planners: list[str], out: Path, repeats_llm: int = rb.REPEATS,
         budget: float | None = None) -> None:
    kakao = rb.KakaoTravel()
    for name in planners:
        repeats = repeats_llm if name == "llm" else 1
        for req in requests:
            for k in range(repeats):
                path = out / name / f"{req['id']}_{k}.json"
                if path.exists():
                    continue
                if name == "llm" and budget is not None and spent(out) >= budget:
                    kakao.save()
                    sys.exit(f"예산 {budget}달러에 닿아서 멈춤 (지금까지 {spent(out):.2f}달러)")
                rain = {s: set(h) for s, h in (req.get("rain") or {}).items()}
                tools = rb.KakaoToolbox(kakao, rain=rain, places=places)
                treq = t.TripRequest(**{x: v for x, v in req.items() if x not in ("id", "rain")})
                selector = LLMSelector(MODEL, strict=True) if name == "llm" else rule_select
                rounds: list = []
                run_planning(treq, tools, selector, rounds=rounds)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({
                    "first": rounds[0][0].model_dump(mode="json"),
                    "final": rounds[-1][0].model_dump(mode="json"),
                    "rounds": len(rounds),
                    "llm": {"calls": selector.calls, "usage": selector.usage, "filled": selector.filled}
                    if name == "llm" else None,
                }, ensure_ascii=False) + "\n")
                cost = f"  누적 {spent(out):.2f}달러" if name == "llm" else ""
                print(f"  {name} {path.stem}  검사 {len(rounds)}번  카카오 누적 {kakao.calls}{cost}", flush=True)
    kakao.save()


# ---------------------------------------------------------------- 채점

def day_rows(trip: Trip, tools, req: dict) -> list[dict]:
    """날짜마다: 이동 말고 오류 있음, 가장 늦은 지연(분), 장소 수, 영업시간 미확인 수, 취향 맞는 수."""
    vio = rb.score_trip(trip, tools)
    prefs = req["preferences"]
    rows = []
    for d in trip.days:
        errs = [v for v in vio if v.date == d.date and v.severity == "error"]
        late = [int(m.group(1)) for v in errs if v.type == "travel_time"
                and (m := re.search(r"(\d+)분 늦게", v.message))]
        sights = [s.place for s in d.stops if s.place.category != "음식점"]
        meals = [s for s in d.stops if s.place.category == "음식점"]
        rows.append({
            "other": any(v.type != "travel_time" for v in errs),
            # 하루 길이와 식사 (하루 일정이 15~16시에 끝나던 문제를 보려고)
            "end": d.stops[-1].end.hour * 60 + d.stops[-1].end.minute if d.stops else None,
            "dinner": any(s.start.hour * 60 + s.start.minute >= 17 * 60 for s in meals),
            "types": Counter(v.type for v in errs),
            "late": max(late, default=0),
            "stops": len(d.stops),
            "unknown_hours": sum(s.place.hours is None for s in d.stops),
            "pref": sum(any(w in " ".join([p.name, p.category or "", *p.tags]) for w in prefs)
                        for p in sights) if prefs else None,
            "sights": len(sights),
        })
    return rows


def hhmm(minutes: list[int]) -> str:
    avg = int(sum(minutes) / len(minutes)) if minutes else 0
    return f"{avg // 60}:{avg % 60:02d}"


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    stops = sum(r["stops"] for r in rows)
    pref_rows = [r for r in rows if r["pref"] is not None]
    types = Counter()
    for r in rows:
        types.update(r["types"])
    return {
        "days": n,
        "violation_1min": round(sum(r["other"] or r["late"] >= 1 for r in rows) / n, 3),
        f"violation_{LATE_OK}min": round(sum(r["other"] or r["late"] >= LATE_OK for r in rows) / n, 3),
        "violation_no_travel": round(sum(r["other"] for r in rows) / n, 3),
        "stops_per_day": round(stops / n, 2),
        # 마지막 날(비행기 시간대로 짧아질 수 있는 날)도 섞여 있다. 일정이 있는 날만
        "avg_end": hhmm([r["end"] for r in rows if r["end"] is not None]),
        "dinner_rate": round(sum(r["dinner"] for r in rows) / n, 3),
        "thin_days": sum(r["stops"] <= 2 for r in rows),
        "unknown_hours_rate": round(sum(r["unknown_hours"] for r in rows) / max(1, stops), 3),
        "pref_match": round(sum(r["pref"] for r in pref_rows) / max(1, sum(r["sights"] for r in pref_rows)), 3),
        "errors_by_type": dict(types.most_common()),
    }


def score(requests: list[dict], places, out: Path) -> None:
    by_id = {p.id: p for p in places}
    matches = rb.load_matches(places)
    kakao = rb.KakaoTravel()
    rows: dict[str, list] = {}
    llm_cost = Counter()
    # 예산으로 중간에 멈췄으면 LLM 플래너를 다 돌린 요청만 비교한다 (세 조건 모두 같은 요청)
    if (out / "llm").exists():
        done = [r for r in requests if len(list((out / "llm").glob(f"{r['id']}_*.json"))) >= rb.REPEATS]
        if len(done) < len(requests):
            print(f"LLM 플래너를 다 돌린 요청 {len(done)}/{len(requests)}건만 채점")
        requests = done
    for req in requests:
        rain = {s: set(h) for s, h in (req.get("rain") or {}).items()}
        tools = rb.MockToolbox(rain=rain, places=places)
        for k in range(rb.REPEATS):
            p = rb.RAW / rb.MODEL / f"{req['id']}_{k}.json"
            run = json.loads(p.read_text()) | {"key": p.stem}
            trip, _, _ = rb.baseline_trip(req, run, by_id, matches)
            rows.setdefault("llm_only", []).extend(day_rows(rb.with_legs(trip, tools, kakao), tools, req))
        for name in ("rule", "llm"):
            for path in sorted((out / name).glob(f"{req['id']}_*.json")):
                saved = json.loads(path.read_text())
                for which in ("first", "final"):
                    trip = Trip.model_validate(saved[which])
                    rows.setdefault(f"{name}_{which}", []).extend(day_rows(trip, tools, req))
                if saved["llm"]:
                    llm_cost["calls"] += saved["llm"]["calls"]
                    llm_cost["input"] += saved["llm"]["usage"]["input"]
                    llm_cost["output"] += saved["llm"]["usage"]["output"]
                    llm_cost["filled"] += saved["llm"]["filled"]
                    llm_cost["runs"] += 1
    kakao.save()

    labels = {"llm_only": "LLM 단독", "rule_first": "규칙, 검사 없음", "rule_final": "규칙 + 검사",
              "llm_first": "LLM 고르기, 검사 없음", "llm_final": "LLM 고르기 + 검사"}
    result = {k: summarize(v) for k, v in rows.items()}
    result["llm_cost"] = dict(llm_cost)
    (out / "score.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f"{'':22}{'1분':>7}{f'{LATE_OK}분':>7}{'이동제외':>9}{'하루':>6}{'미확인':>8}{'취향':>7}{'끝':>7}{'저녁':>6}")
    for k, label in labels.items():
        if k not in result:
            continue
        s = result[k]
        print(f"{label:<18}{s['violation_1min']:>9.1%}{s[f'violation_{LATE_OK}min']:>7.1%}"
              f"{s['violation_no_travel']:>8.1%}{s['stops_per_day']:>7}{s['unknown_hours_rate']:>8.1%}"
              f"{s['pref_match']:>7.1%}{s['avg_end']:>7}{s['dinner_rate']:>6.0%}  {s['errors_by_type']}")
    print("LLM 플래너 비용", dict(llm_cost))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("step", choices=["plan", "score"])
    p.add_argument("--only", help="요청 id 몇 개만 (쉼표)")
    p.add_argument("--planners", default="rule,llm")
    p.add_argument("--out", default="planner", help="runs/ 아래 결과 폴더 (코드 바꾼 전후 비교용)")
    p.add_argument("--repeats", type=int, default=rb.REPEATS, help="LLM 플래너를 요청마다 몇 번 돌릴지")
    p.add_argument("--budget", type=float, help="LLM 플래너가 이 달러를 넘으면 멈춤")
    a = p.parse_args()
    requests = json.loads((rb.ROOT / "eval" / "requests.json").read_text())
    if a.only:
        requests = [r for r in requests if r["id"] in a.only.split(",")]
    places = rb.load_db_places()
    if places is None:
        sys.exit("DB 연결 안 됨")
    out = rb.RUNS / a.out
    if a.step == "plan":
        plan(requests, places, a.planners.split(","), out, a.repeats, a.budget)
    else:
        score(requests, places, out)


if __name__ == "__main__":
    main()
