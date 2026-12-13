"""재계획 응답 시간을 운영과 같은 카카오 클라이언트로 잰다 (첫 조회 cold / 저장 후 warm).

평가 하네스(run_eval)는 디스크에 저장해 둔 이동시간과 느슨한 시간 제한을 써서 실제 사용자보다 빠르거나 느리게 나온다.
여기서는 운영의 RealToolbox + KakaoDirections(시간 제한 3초, 메모리 저장)로, 상황마다 저장을 비우고 한 번(cold),
그대로 한 번 더(warm) 돌린다. 재계획은 규칙만 쓴다 (LLM 비용 없음).

    cd ai && PYTHONPATH=. .venv/bin/python ../eval/replan/latency.py --label p02
"""

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "baseline"))

import run_baseline as rb
import run_eval as ev

from app.agent import events
from app.agent import replan as rp
from app.config import settings
from app.schemas import tools as t
from app.tools.kakao import KakaoDirections
from app.tools.real import RealToolbox


def once(c: dict, trip, tools) -> float:
    day = trip.days[c["day"]]
    at_t = dt.time.fromisoformat(c["at"])
    at = dt.datetime.combine(day.date, at_t)
    loc = ev.where(day, at_t)
    place_id = day.stops[c["place"]].place.id if "place" in c else None
    req = t.ReplanIn(trip=trip, event=t.TripEvent(type=c["kind"], at=at, location=loc, minutes=c.get("minutes"),
                                                  place_id=place_id, message=c["message"]))
    t0 = time.time()
    if c["kind"] == "rain":
        rp.replan_rain(req, tools)
    else:
        events.replan_event(req, tools)
    return round(time.time() - t0, 2)


def main(label: str) -> None:
    if not settings.kakao_rest_api_key:
        sys.exit("카카오 키 없음")
    places = rb.load_db_places()
    if places is None:
        sys.exit("DB 연결 안 됨")
    kakao = KakaoDirections(settings.kakao_rest_api_key)
    tools = RealToolbox(kakao, None, places=places)
    rows = []
    for c in json.loads((HERE / "cases.json").read_text()):
        if c["kind"] not in ev.REPLAN_KINDS or c["kind"] == "free_time":
            continue
        trip = ev.base_trip(c["base"], tools)
        kakao.cache.clear()
        calls = kakao.calls
        cold = once(c, trip, tools)
        cold_calls = kakao.calls - calls
        warm = once(c, trip, tools)
        rows.append({"id": c["id"], "cold": cold, "warm": warm, "kakao_calls": cold_calls})
        print(f"  {c['id']:<8} cold {cold:>6}초  warm {warm:>5}초  카카오 {cold_calls}번", flush=True)
    ev.RUNS.mkdir(parents=True, exist_ok=True)
    (ev.RUNS / f"latency_{label}.json").write_text(json.dumps(rows, indent=1) + "\n")
    for key in ("cold", "warm"):
        xs = [r[key] for r in rows]
        print(f"  {key}: p50 {ev.pct(xs, .5)}  p90 {ev.pct(xs, .9)}  최대 {max(xs)}")
    calls = [r["kakao_calls"] for r in rows]
    print(f"  카카오 호출 1건당: 평균 {sum(calls) / len(calls):.1f}  최대 {max(calls)}  합계 {sum(calls)}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True)
    main(p.parse_args().label)
