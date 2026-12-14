"""여행 중 재계획 평가 (P0-1). 상황 6종 × 5개 = 30개.

    cd ai && python ../eval/replan/run_eval.py --label rule  --understand rule --replan rule
    cd ai && python ../eval/replan/run_eval.py --label llm   --understand llm  --replan llm
    cd ai && python ../eval/replan/run_eval.py --compare rule llm

- 기본 일정은 실행마다 규칙 플래너로 만들고 최종 구간만 카카오로 확인한다 (저장 안 함)
- 채팅 이해와 재계획을 따로 잰다. 재계획은 정답 상황(cases.json)을 넣어서, 이해가 틀려도 재계획 품질은 따로 보인다
- 재계획 방식 이름은 --replan 에 하나 더 붙이면 된다 (규칙 선택지 먼저 구조로 바꾼 뒤 같은 평가셋으로 비교)
- 이동시간: 운영과 같다. 짜고 검사할 땐 보수적 어림, 최종 구간만 카카오 실시간 (저장 안 함, 하루 예산 안에서)
- 돌리기 전에 카카오 없이 한 번 돌려 예상 호출 수를 내고, 남은 평가 예산을 넘을 것 같으면 멈춘다
- 비는 사용자가 말한 시각부터 2시간

재는 것
1. 채팅 이해: 상황 종류, 분(±5), 장소가 맞는지
2. 선택지: 개수, 검사 오류 없는 비율, 식사가 빠진 선택지, 이동 40분 넘는 구간
3. 전략 다양성 (사용자 관점, 12/13 고정): 선택지 문구로 바꾸기 / 빼고 쉬기 / 쉬었다 원래대로 / 원래대로(밀기·순서)
   중 무엇인지, 한 상황 안에서 2가지 이상으로 갈리는 비율, 남은 장소가 겹치는 정도
5. 카카오 확인: 호출 수, 검사 어림보다 실제가 길었던 구간 비율(구간 단위), 확인에서 고쳐야 했던 일정 비율(하루 단위)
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

import run_baseline as rb

from app.agent import confirm, entry, gap
from app.agent import replan as rp
from app.agent import understand as un
from app.agent.graph import run_planning
from app.agent.kinds import is_meal
from app.agent.select import rule_select
from app.config import settings
from app.schemas import tools as t
from app.schemas.itinerary import Day, Trip
from app.tools.budget import Budget, default_budget
from app.tools.kakao import KakaoDirections
from app.tools.real import RealToolbox
from app.tools.routes import RouteBook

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


def base_trip(rid: str, new_tools) -> tuple[Trip, RouteBook]:
    """규칙 플래너로 짜고 최종 구간만 카카오로 확인한 기본 일정. 실행마다 새로 (카카오 정책상 저장 안 함)."""
    req = next(r for r in json.loads((ROOT / "eval" / "requests.json").read_text()) if r["id"] == rid)
    treq = t.TripRequest(**{k: v for k, v in req.items() if k not in ("id", "rain")})
    tools = new_tools()
    out = run_planning(treq, tools, rule_select)
    return confirm.confirm_trip(treq, out.trip, tools).trip, tools.book


def user_strategy(label: str) -> str:
    """사용자 관점 전략 (12/13 고정, 홀드아웃 전). 사용자가 읽는 선택지 문구로 정한다."""
    if "빼고" in label:
        return "빼고 쉬기"
    if "쉬었다 가기" in label:
        return "쉬었다 원래대로"
    if any(w in label for w in ("밀기", "순서", "다음 일정으로")):
        return "원래대로"
    return "바꾸기"


def where(day: Day, at: dt.time, kind: str | None = None, place: int | None = None) -> t.LatLng:
    """그 시각에 여행자가 있는 곳 (12/13 점검).
    - 웨이팅·문 닫음: 말한 그 가게 앞 (줄 서 있거나 막 도착해서 못 들어감). 일정상 시작 전이어도 그곳
    - 비·늦음·피곤·빈 시간: 이미 시작한 마지막 일정 (머무는 중이면 거기, 이동 중이면 막 떠난 곳),
      첫 일정 전이면 첫 일정 (숙소 위치가 없어서 대신)"""
    if kind in ("waiting", "closed") and place is not None:
        p = day.stops[place].place
        return t.LatLng(lat=p.lat, lng=p.lng)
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


def run(label: str, understand_mode: str, replan_mode: str, cases_file: str = "cases.json",
        dry: bool = False, plan: dict | None = None, max_kakao: int | None = None,
        max_dollars: float | None = None) -> dict:
    """dry: 카카오 없이 돌려서 예상 호출 수만 센다 (이해도 규칙, LLM 비용 없음)."""
    places = rb.load_db_places()
    if places is None:
        sys.exit("DB 연결 안 됨")
    kakao = None if dry else KakaoDirections(settings.kakao_rest_api_key)
    budget = None if dry else eval_budget()

    def new_tools():
        # 요청마다 새 RouteBook (확인한 값은 그 요청 안에서만)
        return RealToolbox(None, None, book=RouteBook(kakao, budget), places=places)

    meters = []
    llm_u = llm_r = None
    if understand_mode == "llm" and not dry:
        meters.append(Meter(15))
        llm_u = un.LLMUnderstander(client=meters[-1])
    if replan_mode == "llm" and not dry:
        meters.append(Meter(30))
        llm_r = rp.LLMReplanner(client=meters[-1])
    cases = json.loads((HERE / cases_file).read_text())
    results = []
    bases: dict[str, Trip] = {}
    base_books: list[RouteBook] = []
    stopped = None
    for c in cases:
        # 상한: 지금까지 쓴 것 + 남은 예상(드라이런)이 넘으면 이 상황 전에 멈춘다
        if plan and max_kakao is not None:
            used = sum(b.asked for b in base_books) + sum(r.get("kakao", {}).get("asked", 0) for r in results)
            left = (sum(n for b, n in plan["per_base"].items() if b not in bases)
                    + sum(plan["per_case"].get(x["id"], 0) for x in cases[len(results):]))
            if used + left > max_kakao:
                stopped = f"카카오 상한 {max_kakao}회: 쓴 {used} + 남은 예상 {left}"
        if max_dollars is not None and sum(v["dollars"] for v in cost(meters).values()) > max_dollars:
            stopped = f"Claude 상한 {max_dollars}달러 넘음"
        if stopped:
            print(f"  멈춤 ({stopped}), {c['id']} 부터 안 잼", flush=True)
            break
        if c["base"] not in bases:
            bases[c["base"]], book = base_trip(c["base"], new_tools)
            base_books.append(book)
        trip = bases[c["base"]]
        day = trip.days[c["day"]]
        at_t = dt.time.fromisoformat(c["at"])
        at = dt.datetime.combine(day.date, at_t)
        loc = where(day, at_t, c["kind"], c.get("place"))
        place_id = day.stops[c["place"]].place.id if "place" in c else None
        row = {"id": c["id"], "kind": c["kind"],
               "before": [s.place.name for s in day.stops if s.start >= at_t]}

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

        # 2. 정답 상황으로 재계획 (운영과 같은 경로: 선택지 만들기 -> 카카오 확인·수리)
        event = t.TripEvent(type=c["kind"], at=at, location=loc, minutes=c.get("minutes"),
                            place_id=place_id, message=c["message"])
        tools = new_tools()
        t0 = time.time()
        if c["kind"] == "free_time":
            nxt = next((s for s in day.stops if s.start > at_t), None)
            until = dt.datetime.combine(day.date, nxt.start if nxt else dt.time(19, 0))
            out = gap.fill_gap(t.FillGapIn(location=loc, now=at, until=until, next_stop=nxt), tools)
            row["replan_sec"] = round(time.time() - t0, 2)
            row["suggestions"] = [s.place.name for s in out.suggestions]
            results.append(row)
            if not dry:
                print(f"  {c['id']:<8} 이해 {got.kind:<9} 추천 {len(out.suggestions)}곳  {row['replan_sec']}초",
                      flush=True)
            continue
        req = t.ReplanIn(trip=trip, event=event)
        if c["kind"] == "rain" and llm_r is not None:
            out = confirm.confirm_options(req, rp.replan_rain(req, tools, llm_r), tools)
        else:
            out = entry.replan(req, tools)
        row["replan_sec"] = round(time.time() - t0, 2)
        row["status"] = out.status
        row["message"] = out.message
        book = tools.book
        row["kakao"] = {"wanted": len(book.wanted), "asked": book.asked, "real": len(book.real),
                        "over": len(book.over), "rough": len(book.rough), "stages": book.stages,
                        "rough_why": dict(book.reasons)}

        opts = []
        for o in out.options:
            after = o.trip.days[c["day"]]
            meals_before = {s.meal for s in day.stops if s.meal and s.start >= at_t}
            meals_after = {s.meal for s in after.stops if s.meal}
            opts.append({
                "label": o.label,
                "strategy": strategy(day, after, at_t),
                "user_strategy": user_strategy(o.label),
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
        if dry:
            continue  # 예상 호출 수만 센다. 결과는 보지 않는다 (홀드아웃을 미리 보지 않게)
        print(f"  {c['id']:<8} 이해 {got.kind:<9} 선택지 {len(opts)}개 "
              f"{[o['user_strategy'] for o in opts]}  {row['replan_sec']}초  카카오 {book.asked}", flush=True)
    base = {"wanted": sum(len(b.wanted) for b in base_books), "asked": sum(b.asked for b in base_books),
            "real": sum(len(b.real) for b in base_books), "over": sum(len(b.over) for b in base_books),
            "rough": sum(len(b.rough) for b in base_books),
            "stages": [s for b in base_books for s in b.stages],
            "rough_why": dict(sum((b.reasons for b in base_books), Counter()))}
    if dry:
        return {"base": base["wanted"], "cases": sum(r.get("kakao", {}).get("wanted", 0) for r in results),
                "per_base": {b: len(bk.wanted) for b, bk in zip(bases, base_books)},
                "per_case": {r["id"]: r.get("kakao", {}).get("wanted", 0) for r in results}, "rows": results}
    base["stopped"] = stopped
    base["kakao_sent"] = kakao.sent
    rough = base.get("rough", 0) + sum(r.get("kakao", {}).get("rough", 0) for r in results)
    base["valid"] = rough == 0
    if rough:
        why = Counter(base["rough_why"])
        for r in results:
            why.update(r.get("kakao", {}).get("rough_why", {}))
        print(f"  무효: 카카오를 못 불러 어림값으로 남은 구간 {rough}개. 이 결과는 검증으로 쓰지 않는다")
        print(f"  어림값 원인: 기본 일정 {base['rough_why']}, "
              f"상황 {[(r['id'], r['kakao']['rough_why']) for r in results if r.get('kakao', {}).get('rough_why')]}")
    print(f"  카카오에 실제로 보낸 요청: {kakao.sent} (실패 종류 {dict(kakao.reasons)})")
    RUNS.mkdir(parents=True, exist_ok=True)
    (RUNS / f"{label}.json").write_text(json.dumps({"base": base, "rows": results}, ensure_ascii=False,
                                                   indent=1) + "\n")
    spent = cost(meters)
    (RUNS / f"{label}_cost.json").write_text(json.dumps(spent, indent=1) + "\n")
    report(label, results, base)
    print("  비용:", spent or "LLM 안 씀", f"합계 {sum(v['dollars'] for v in spent.values()):.4f}달러")
    return {}


def eval_budget() -> Budget:
    b = default_budget()
    b.env = "eval"
    return b


def preflight(cases_file: str, force: bool, max_kakao: int | None = None) -> dict:
    """카카오 없이 한 번 돌려 예상 호출 수를 내고, 남은 평가 예산과 비교한다.
    실제로는 수리(3단계) 때 몇 건 더 부를 수 있어서 1.3배로 본다."""
    est = run(  "dry", "rule", "rule", cases_file, dry=True)
    need = math.ceil((est["base"] + est["cases"]) * 1.3)
    budget = eval_budget()
    left = budget.remaining()
    print(f"  예상 카카오 호출: 기본 일정 {est['base']} + 상황 {est['cases']} (여유 넣어 {need}) / 남은 평가 예산 {left}")
    if need > left and not force:
        sys.exit("  남은 예산을 넘을 것 같아 멈춤. 줄이거나 --force")
    if max_kakao is not None and est["base"] + est["cases"] + 1 > max_kakao:
        sys.exit(f"  예상 호출 {est['base'] + est['cases']} + 확인 1 이 상한 {max_kakao}회를 넘어 멈춤")
    # 장부는 이 컴퓨터에서 센 것만 안다 (카카오 쪽 실제 남은 한도는 모름). 한 번 불러 보고 안 되면 멈춘다
    if not budget.allows():
        sys.exit("  평가 예산 없음")
    k = KakaoDirections(settings.kakao_rest_api_key)
    probe = k.minutes(t.LatLng(lat=33.4, lng=126.3), t.LatLng(lat=33.45, lng=126.4),
                      dt.date.today() + dt.timedelta(days=1), dt.time(10))
    if k.sent:
        budget.record()
    if probe is None:
        sys.exit(f"  카카오 응답 없음 ({k.last_error}). 어림값이 섞이면 검증이 안 되니 멈춤")
    print("  확인 호출 1건 정상")
    return est


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0.0


def rows_of(data) -> list[dict]:
    return data["rows"] if isinstance(data, dict) else data


def relabel(results: list[dict]) -> None:
    """o["strategy2"] (일정 이름 기준), o["user_strategy"] (문구 기준) 를 채운다. 예전 결과도 비교되게."""
    cases = {c["id"]: c for f in HERE.glob("cases*.json") for c in json.loads(f.read_text())}
    for r in results:
        c = cases[r["id"]]
        at = dt.time.fromisoformat(c["at"])
        before = r.get("before")
        if before is None and (RUNS / f"base_{c['base']}.json").exists():
            base = Trip.model_validate_json((RUNS / f"base_{c['base']}.json").read_text())
            before = [s.place.name for s in base.days[c["day"]].stops if s.start >= at]
        for o in r.get("options", []):
            o.setdefault("user_strategy", user_strategy(o["label"]))
            if before is not None:
                after = [x.split(" ", 1)[1] for x in o["stops"] if dt.time.fromisoformat(x[:5]) >= at]
                o["strategy2"] = strategy_by_names(before, after)


def split(rows: list[dict], key: str) -> str:
    multi = [r for r in rows if len(r["options"]) >= 2]
    n = sum(len({o[key] for o in r["options"]}) > 1 for r in multi)
    return f"{n}/{len(rows)}"


def summary(results: list[dict], base: dict | None = None) -> dict:
    relabel(results)
    # 지표 정의 (12/13 동결, 홀드아웃 측정까지 안 바꿈)
    # - 고칠 게 없는 상황(status=no_change)은 선택지 지표에서 빼고, 정상 응답이 나갔는지로 따로 판정
    # - 선택지 0개 / 2개 이상 / 전략 갈림은 고칠 게 있는 상황 기준
    all_rp = [r for r in results if r["kind"] in REPLAN_KINDS]
    none_rows = [r for r in all_rp if r.get("status") == "no_change"]
    rp_rows = [r for r in all_rp if r.get("status") != "no_change"]
    rain = [r for r in rp_rows if r["kind"] == "rain"]
    opts = [o for r in rp_rows for o in r["options"]]
    multi = [r for r in rp_rows if len(r["options"]) >= 2]
    out = {
        "고칠 게 있는 상황": len(rp_rows),
        "고칠 게 없는 상황: 정상 응답(영향 없음 문구, 선택지 없음)": (
            f"{sum(bool(r.get('message')) and not r['options'] for r in none_rows)}/{len(none_rows)}"
            + (f" {[r['id'] for r in none_rows]}" if none_rows else "")),
        "이해 종류 맞음": sum(r["understand"]["kind_ok"] for r in results) / len(results),
        "이해 분·장소 맞음": sum(r["understand"]["minutes_ok"] and r["understand"]["place_ok"]
                           for r in results) / len(results),
        "선택지 0개 (고칠 게 있는 상황)": sum(not r["options"] for r in rp_rows),
        "선택지 2개 이상 (고칠 게 있는 상황 기준)": f"{len(multi)}/{len(rp_rows)} = {len(multi) / len(rp_rows):.0%}",
        "선택지 평균": len(opts) / len(rp_rows),
        "검사 오류 있는 선택지": sum(o["errors"] > 0 for o in opts),
        "식사 빠진 선택지 (문구에 건너뜀 표시된 것)": f"{sum(bool(o['meal_lost']) for o in opts)} "
                                         f"({sum(bool(o['meal_lost']) and '건너뛰고' in o['label'] for o in opts)})",
        "40분 넘는 이동 있는 선택지": sum(o["long_moves"] > 0 for o in opts),
        "전략이 갈림 (사용자 관점, 2개 이상 중)": (sum(len({o["user_strategy"] for o in r["options"]}) >= 2
                                           for r in multi) / len(multi)) if multi else 0.0,
        "비 상황 전략 갈림 (사용자 관점)": split(rain, "user_strategy"),
        "비 상황 전략 (사용자 관점)": [[o["user_strategy"] for o in r["options"]] for r in rain],
        "전략 분포 (사용자 관점)": dict(Counter(o["user_strategy"] for o in opts)),
        "남은 장소 겹침 평균": (statistics.mean(r["overlap"] for r in multi) if multi else None),
        "빈 시간 추천 0곳": sum(not r["suggestions"] for r in results if r["kind"] == "free_time"),
        "이해 p50·p90·최대(초)": [pct([r["understand_sec"] for r in results], q) for q in (0.5, 0.9, 1.0)],
        "재계획 p50·p90·최대(초)": [pct([r["replan_sec"] for r in all_rp], q) for q in (0.5, 0.9, 1.0)],
    }
    k = [r["kakao"] for r in rp_rows if "kakao" in r]
    if k:
        real = sum(x["real"] for x in k)
        stages = [s for x in k for s in x["stages"]]
        out.update({
            "재계획 1건당 카카오 호출 평균·최대": [round(statistics.mean(x["asked"] for x in k), 1),
                                       max(x["asked"] for x in k)],
            "구간 단위: 실제가 검사 어림보다 긴 비율": f"{sum(x['over'] for x in k)}/{real}",
            "선택지 단위: 확인 단계 1(그대로)/2(조정)/3(다시 짬)/4(못 고쳐 뺌)": dict(sorted(Counter(stages).items())),
            "어림값으로 남은 구간 (예산·실패)": sum(x["rough"] for x in k),
        })
    if base:
        days = Counter(base["stages"])
        out.update({
            "일정 생성 카카오 호출 (기본 일정 합계)": base["asked"],
            "일정 생성 구간 단위: 실제가 어림보다 긴 비율": f"{base['over']}/{base['real']}",
            "일정 생성 하루 단위: 단계 1/2/3/4": dict(sorted(days.items())),
        })
    return out


def report(label: str, results: list[dict], base: dict | None = None) -> None:
    print(f"\n[{label}]")
    for k, v in summary(results, base).items():
        print(f"  {k}: {round(v, 3) if isinstance(v, float) else v}")
    by_kind = Counter()
    for r in results:
        by_kind[r["kind"]] += r["understand"]["kind_ok"]
    print("  상황별 이해 맞음:", dict(by_kind))
    for r in results:
        if not r["understand"]["kind_ok"]:
            print(f"    이해 틀림 {r['id']}: {r['understand']['kind']}")


def compare(labels: list[str]) -> None:
    data = {lb: json.loads((RUNS / f"{lb}.json").read_text()) for lb in labels}
    rows = {lb: summary(rows_of(d), d.get("base") if isinstance(d, dict) else None) for lb, d in data.items()}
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
    p.add_argument("--force", action="store_true", help="예상 호출이 남은 예산을 넘어도 돌림")
    p.add_argument("--max-kakao", type=int, help="이번 실행 카카오 상한 (확인 1건 포함). 넘을 것 같으면 멈춤")
    p.add_argument("--max-dollars", type=float, help="이번 실행 Claude 비용 상한. 넘으면 멈춤")
    a = p.parse_args()
    if a.compare:
        compare(a.compare)
    else:
        est = preflight(a.cases, a.force, a.max_kakao)
        run(a.label, a.understand, a.replan, a.cases, plan=est,
            max_kakao=a.max_kakao - 1 if a.max_kakao else None, max_dollars=a.max_dollars)
