"""여행 중 재계획 평가 (P0-1). 상황 6종 × 5개 = 30개.

    cd ai && python ../eval/replan/run_eval.py --label rule  --understand rule --replan rule
    cd ai && python ../eval/replan/run_eval.py --label llm   --understand llm  --replan llm
    cd ai && python ../eval/replan/run_eval.py --compare rule llm

- 기본 일정은 규칙 플래너로 한 번 만들어 runs/base_<요청>.json 에 둔다 (없으면 만든다). 방식을 바꿔도 같은 일정
- 채팅 이해와 재계획을 따로 잰다. 재계획은 정답 상황(cases.json)을 넣어서, 이해가 틀려도 재계획 품질은 따로 보인다
- 재계획 방식 이름은 --replan 에 하나 더 붙이면 된다 (규칙 선택지 먼저 구조로 바꾼 뒤 같은 평가셋으로 비교)
- 이동시간은 카카오 길찾기 (eval/baseline 과 같은 캐시), 비는 사용자가 말한 시각부터 2시간

재는 것
1. 채팅 이해: 상황 종류, 분(±5), 장소가 맞는지
2. 선택지: 개수, 검사 오류 없는 비율, 식사가 빠진 선택지, 이동 40분 넘는 구간
3. 전략 다양성: 선택지마다 바꾸기·빼기·밀기·마무리 중 무엇인지, 한 상황 안에서 전략이 갈리는 비율, 남은 장소가 겹치는 정도
4. 응답 시간: 이해·재계획 각각 p50·p90·최대
"""

import argparse
import datetime as dt
import json
import math
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "eval" / "baseline"))

import httpx
import run_baseline as rb

from app.agent import events, gap
from app.agent import replan as rp
from app.agent import understand as un
from app.agent.graph import run_planning
from app.agent.kinds import is_meal
from app.agent.select import rule_select
from app.schemas import tools as t
from app.schemas.itinerary import Day, Trip
from app.tools.mock import MockToolbox

RUNS = HERE / "runs"
# 100만 토큰당 달러 (입력, 출력)
PRICE = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00)}


class Meter:
    """Anthropic 클라이언트를 감싸서 모델별 토큰과 호출 수를 센다 (실패해서 예외가 난 호출은 못 셈)."""

    def __init__(self, timeout: float):
        import anthropic

        from app.config import settings

        self.inner = anthropic.Anthropic(api_key=settings.anthropic_api_key or None,
                                         timeout=timeout, max_retries=1)
        self.messages = self
        self.usage: dict[str, Counter] = {}

    def _count(self, model: str, res):
        u = self.usage.setdefault(model, Counter())
        u["calls"] += 1
        u["input"] += res.usage.input_tokens
        u["output"] += res.usage.output_tokens
        return res

    def parse(self, **kw):
        return self._count(kw["model"], self.inner.messages.parse(**kw))

    def create(self, **kw):
        return self._count(kw["model"], self.inner.messages.create(**kw))


def cost(meters: list["Meter"]) -> dict:
    out = {}
    for m in meters:
        for model, u in m.usage.items():
            o = out.setdefault(model, Counter())
            o.update(u)
    for model, u in out.items():
        pin, pout = PRICE.get(model, (0, 0))
        u["dollars"] = round(u["input"] * pin / 1e6 + u["output"] * pout / 1e6, 4)
    return {k: dict(v) for k, v in out.items()}
REPLAN_KINDS = {"rain", "delay", "waiting", "tired", "closed"}
MOVE_CAP = rp.MAX_MOVE_MINUTES


def base_trip(rid: str, tools) -> Trip:
    path = RUNS / f"base_{rid}.json"
    if not path.exists():
        req = next(r for r in json.loads((ROOT / "eval" / "requests.json").read_text()) if r["id"] == rid)
        treq = t.TripRequest(**{k: v for k, v in req.items() if k not in ("id", "rain")})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(run_planning(treq, tools, rule_select).trip.model_dump_json())
    return Trip.model_validate_json(path.read_text())


def where(day: Day, at: dt.time) -> t.LatLng:
    """그 시각에 있는 곳: 이미 시작한 마지막 일정, 없으면 첫 일정"""
    started = [s for s in day.stops if s.start <= at] or day.stops[:1]
    p = started[-1].place
    return t.LatLng(lat=p.lat, lng=p.lng)


def strategy(before: Day, after: Day, at: dt.time) -> str:
    """선택지가 무엇을 했는지. 바꾸기(새 장소) > 마무리(남은 관광 전부 뺌) > 빼기 > 밀기(시각만)"""
    todo = [s for s in before.stops if s.start >= at]
    old_places = {s.place.id for s in before.stops}
    new_places = [s for s in after.stops if s.place.id not in old_places]
    if new_places:
        return "바꾸기"
    kept = {s.id for s in after.stops}
    removed = [s for s in todo if s.id not in kept]
    left_sights = [s for s in after.stops if s.start >= at and not is_meal(s.place)]
    if removed and not left_sights:
        return "마무리"
    if removed or len([s for s in after.stops if s.end > at]) < len([s for s in before.stops if s.end > at]):
        return "빼기"
    shifted = any(s.start != b.start for s in after.stops for b in before.stops if s.id == b.id)
    return "밀기" if shifted else "그대로"


def strategy_by_names(before: list[str], after: list[str]) -> str:
    """저장된 결과(남은 일정 이름)만으로 다시 매기는 전략. strategy() 와 달리 지금 있는 곳을 일찍 끝낸 것은 빼기로 안 친다.
    새 장소를 끼우기만 하고 원래 남은 곳을 다 지키면 "쉬었다 가기"."""
    new = [n for n in after if n not in before]
    removed = [n for n in before if n not in after]
    if new and not removed:
        return "쉬었다 가기"
    if new:
        return "바꾸기"
    if removed:
        return "빼기"
    return "밀기"


def overlap(a: Day, b: Day, at: dt.time) -> float:
    sa = {s.place.id for s in a.stops if s.start >= at}
    sb = {s.place.id for s in b.stops if s.start >= at}
    return len(sa & sb) / len(sa | sb) if sa | sb else 1.0


def run(label: str, understand_mode: str, replan_mode: str, cases_file: str = "cases.json") -> None:
    kakao = rb.KakaoTravel()
    places = rb.load_db_places()
    if places is None:
        sys.exit("DB 연결 안 됨")
    tools = rb.KakaoToolbox(kakao, places=places)
    # 상황마다 조회한 서로 다른 구간 (캐시가 없으면 이만큼 카카오를 부른다 = 첫 조회 호출 수)
    keys: set[str] = set()
    # 운영 카카오 클라이언트는 같은 구간을 1시간 단위로 저장한다. 운영에서 부를 횟수는 이쪽
    hour_keys: set[tuple] = set()
    real_minutes = tools.travel_minutes

    def counted(a, b, mode="car", date=None, at=None):
        if mode == "car" and date is not None and at is not None:
            keys.add(kakao.route_key(a, b, date, at))
            hour_keys.add((round(a.lat, 5), round(a.lng, 5), round(b.lat, 5), round(b.lng, 5), date, at.hour))
        try:
            return real_minutes(a, b, mode, date, at)
        except httpx.HTTPStatusError:
            # 카카오 한도 초과 등: 저장 안 된 구간은 어림값(여유 1.5배)으로 이어가고 센다. 결과에 표시됨
            misses.add((a.lat, a.lng, b.lat, b.lng))
            return math.ceil(MockToolbox().travel_minutes(a, b, mode) * 1.5)

    misses: set[tuple] = set()
    tools.travel_minutes = counted
    # 운영과 같은 시간 제한 (이해 15초, 재계획 30초)
    meters = []
    llm_u = llm_r = None
    if understand_mode == "llm":
        meters.append(Meter(15))
        llm_u = un.LLMUnderstander(client=meters[-1])
    if replan_mode == "llm":
        meters.append(Meter(30))
        llm_r = rp.LLMReplanner(client=meters[-1])
    cases = json.loads((HERE / cases_file).read_text())
    results = []
    for c in cases:
        trip = base_trip(c["base"], tools)
        day = trip.days[c["day"]]
        at_t = dt.time.fromisoformat(c["at"])
        at = dt.datetime.combine(day.date, at_t)
        loc = where(day, at_t)
        place_id = day.stops[c["place"]].place.id if "place" in c else None
        row = {"id": c["id"], "kind": c["kind"]}

        # 1. 채팅 이해
        t0 = time.time()
        got = un.understand(t.UnderstandIn(message=c["message"], at=at, location=loc, trip=trip), llm_u)
        row["understand_sec"] = round(time.time() - t0, 2)
        ev = got.event
        row["understand"] = {
            "kind": got.kind, "source": got.source,
            "kind_ok": got.kind == c["kind"],
            "minutes_ok": "minutes" not in c or (ev is not None and ev.minutes is not None
                                                 and abs(ev.minutes - c["minutes"]) <= 5),
            "place_ok": place_id is None or (ev is not None and ev.place_id == place_id),
        }

        # 2. 정답 상황으로 재계획
        keys.clear()
        hour_keys.clear()
        event = t.TripEvent(type=c["kind"], at=at, location=loc, minutes=c.get("minutes"),
                            place_id=place_id, message=c["message"])
        t0 = time.time()
        if c["kind"] == "free_time":
            nxt = next((s for s in day.stops if s.start > at_t), None)
            until = dt.datetime.combine(day.date, nxt.start if nxt else dt.time(19, 0))
            out = gap.fill_gap(t.FillGapIn(location=loc, now=at, until=until, next_stop=nxt), tools)
            row["replan_sec"] = round(time.time() - t0, 2)
            row["routes"] = len(keys)
            row["suggestions"] = [s.place.name for s in out.suggestions]
            results.append(row)
            print(f"  {c['id']:<8} 이해 {got.kind:<9} 추천 {len(out.suggestions)}곳  {row['replan_sec']}초", flush=True)
            continue
        req = t.ReplanIn(trip=trip, event=event)
        if c["kind"] == "rain":
            out = rp.replan_rain(req, tools, llm_r)
        else:
            out = events.replan_event(req, tools)
        row["replan_sec"] = round(time.time() - t0, 2)
        row["routes"] = len(keys)
        row["routes_hour"] = len(hour_keys)

        opts = []
        for o in out.options:
            after = o.trip.days[c["day"]]
            meals_before = {s.meal for s in day.stops if s.meal and s.start >= at_t}
            meals_after = {s.meal for s in after.stops if s.meal}
            opts.append({
                "label": o.label,
                "strategy": strategy(day, after, at_t),
                "errors": sum(v.severity == "error" for v in o.violations),
                "meal_lost": sorted(meals_before - meals_after),
                # 바뀐 일정으로 가는 이동만 (기본 일정에 원래 있던 긴 이동은 안 셈)
                "long_moves": sum(leg.minutes > MOVE_CAP for leg, nxt in zip(after.legs, after.stops[1:])
                                  if nxt.place.id not in {s.place.id for s in day.stops}),
                "stops": [f"{s.start:%H:%M} {s.place.name}" for s in after.stops if s.end > at_t],
            })
        pairs = [(a, b) for i, a in enumerate(out.options) for b in out.options[i + 1:]]
        row["options"] = opts
        row["overlap"] = (round(statistics.mean(overlap(a.trip.days[c["day"]], b.trip.days[c["day"]], at_t)
                                                for a, b in pairs), 2) if pairs else None)
        results.append(row)
        print(f"  {c['id']:<8} 이해 {got.kind:<9} 선택지 {len(opts)}개 "
              f"{[o['strategy'] for o in opts]}  {row['replan_sec']}초  구간 {row['routes']}", flush=True)
    kakao.save()
    if misses:
        print(f"  주의: 카카오를 못 불러 어림값을 쓴 구간 {len(misses)}개")
    RUNS.mkdir(parents=True, exist_ok=True)
    (RUNS / f"{label}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n")
    spent = cost(meters)
    (RUNS / f"{label}_cost.json").write_text(json.dumps(spent, indent=1) + "\n")
    report(label, results)
    print("  비용:", spent or "LLM 안 씀", f"합계 {sum(v['dollars'] for v in spent.values()):.4f}달러")


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0


def relabel(results: list[dict]) -> None:
    """저장된 결과에 strategy_by_names 로 다시 매긴 전략(o["strategy2"])을 붙인다."""
    cases = {c["id"]: c for f in HERE.glob("cases*.json") for c in json.loads(f.read_text())}
    bases: dict[str, Trip] = {}
    for r in results:
        c = cases[r["id"]]
        if c["base"] not in bases:
            bases[c["base"]] = Trip.model_validate_json((RUNS / f"base_{c['base']}.json").read_text())
        at = dt.time.fromisoformat(c["at"])
        # 지금 있는 곳(이미 시작한 일정)은 빼고 앞으로 갈 곳만 비교
        before = [s.place.name for s in bases[c["base"]].days[c["day"]].stops if s.start >= at]
        for o in r.get("options", []):
            after = [x.split(" ", 1)[1] for x in o["stops"] if dt.time.fromisoformat(x[:5]) >= at]
            o["strategy2"] = strategy_by_names(before, after)


def split(rows: list[dict], key: str) -> str:
    multi = [r for r in rows if len(r["options"]) >= 2]
    n = sum(len({o[key] for o in r["options"]}) > 1 for r in multi)
    return f"{n}/{len(rows)}"


def summary(results: list[dict]) -> dict:
    relabel(results)
    rp_rows = [r for r in results if r["kind"] in REPLAN_KINDS]
    rain = [r for r in results if r["kind"] == "rain"]
    opts = [o for r in rp_rows for o in r["options"]]
    multi = [r for r in rp_rows if len(r["options"]) >= 2]
    return {
        "이해 종류 맞음": sum(r["understand"]["kind_ok"] for r in results) / len(results),
        "이해 분·장소 맞음": sum(r["understand"]["minutes_ok"] and r["understand"]["place_ok"]
                           for r in results) / len(results),
        "선택지 0개": sum(not r["options"] for r in rp_rows),
        "선택지 2개 이상": len(multi) / len(rp_rows),
        "선택지 평균": len(opts) / len(rp_rows),
        "검사 오류 있는 선택지": sum(o["errors"] > 0 for o in opts),
        "식사 빠진 선택지": sum(bool(o["meal_lost"]) for o in opts),
        "40분 넘는 이동 있는 선택지": sum(o["long_moves"] > 0 for o in opts),
        "전략이 갈림 (2개 이상 중)": (sum(len({o["strategy"] for o in r["options"]}) >= 2 for r in multi)
                                / len(multi)) if multi else 0.0,
        "남은 장소 겹침 평균": (statistics.mean(r["overlap"] for r in multi) if multi else None),
        "전략 분포": dict(Counter(o["strategy"] for o in opts)),
        "빈 시간 추천 0곳": sum(not r["suggestions"] for r in results if r["kind"] == "free_time"),
        "비 상황 전략 갈림 (기존 매김 / 일정 이름 기준)": f"{split(rain, 'strategy')} / {split(rain, 'strategy2')}",
        "비 상황 전략 (일정 이름 기준)": [[o["strategy2"] for o in r["options"]] for r in rain],
        "재계획 1건당 조회 구간 평균·최대": ([round(statistics.mean(r["routes"] for r in rp_rows), 1),
                                     max(r["routes"] for r in rp_rows)] if "routes" in rp_rows[0] else "기록 없음"),
        "재계획 1건당 운영 카카오 호출 평균·최대": ([round(statistics.mean(r["routes_hour"] for r in rp_rows), 1),
                                        max(r["routes_hour"] for r in rp_rows)]
                                       if "routes_hour" in rp_rows[0] else "기록 없음"),
        "이해 p50·p90·최대(초)": [pct([r["understand_sec"] for r in results], q) for q in (0.5, 0.9, 1.0)],
        "재계획 p50·p90·최대(초)": [pct([r["replan_sec"] for r in results], q) for q in (0.5, 0.9, 1.0)],
    }


def report(label: str, results: list[dict]) -> None:
    print(f"\n[{label}]")
    for k, v in summary(results).items():
        print(f"  {k}: {round(v, 3) if isinstance(v, float) else v}")
    by_kind = Counter()
    for r in results:
        by_kind[r["kind"]] += r["understand"]["kind_ok"]
    print("  상황별 이해 맞음:", dict(by_kind))
    for r in results:
        if not r["understand"]["kind_ok"]:
            print(f"    이해 틀림 {r['id']}: {r['understand']['kind']}")


def compare(labels: list[str]) -> None:
    rows = {lb: summary(json.loads((RUNS / f"{lb}.json").read_text())) for lb in labels}
    keys = list(next(iter(rows.values())))
    print(f"{'':28}" + "".join(f"{lb:>18}" for lb in labels))
    for k in keys:
        cells = []
        for lb in labels:
            v = rows[lb][k]
            cells.append(f"{v:.2f}" if isinstance(v, float) else str(v))
        print(f"{k:<26}" + "".join(f"{c:>18}" for c in cells))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--label", default="rule")
    p.add_argument("--understand", choices=["rule", "llm"], default="rule")
    p.add_argument("--replan", choices=["rule", "llm"], default="rule")
    p.add_argument("--compare", nargs="+")
    p.add_argument("--cases", default="cases.json", help="평가셋 파일 (cases_rain_holdout.json: 규칙 고칠 때 안 본 비 상황)")
    a = p.parse_args()
    if a.compare:
        compare(a.compare)
    else:
        run(a.label, a.understand, a.replan, a.cases)
