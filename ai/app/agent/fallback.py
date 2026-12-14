"""재계획 대체 사다리 (12/13). 선택지가 모자라면 아래 차례로 채운다. 이동시간 공식과 영업시간 검사는 그대로.

1. 관광지 머무는 시간을 최소(30분)까지 줄여서 같은 규칙을 다시 돌린다
2. 새 장소를 넣지 않는 안: 문제 일정(비 맞는 곳, 기다리는 곳, 문 닫은 곳, 다음 관광지) 빼고 쉬기
3. 그래도 0개면: 남은 관광지 빼고 마무리 -> 예약만 남기고 마무리
4. 그것도 검사를 못 통과하면(예약 시각에 못 감) 예약만 남긴 일정을 위반 표시와 함께 낸다. 선택지 0개는 내지 않는다

1·2 는 선택지가 2개보다 적을 때 (2 는 식사를 빼지 않음), 3·4 는 0개일 때만 (3 은 식사도 뺄 수 있음, 앞에 식사 빼고 쉬기).
"""

import itertools

from app.agent import events
from app.agent import replan as rp
from app.agent.kinds import is_meal
from app.schemas import tools as t
from app.schemas.itinerary import Leg
from app.tools.mock import MockToolbox

ENOUGH = 2


def _situation(req: t.ReplanIn, tools: MockToolbox) -> rp.Situation | None:
    """빼기 안을 만들 상황과 뺄 일정. 상황마다 규칙 쪽과 같은 기준으로."""
    sit = rp.situation(req, tools)
    if sit is None:
        return None
    ev = req.event
    at = rp._m(ev.at.time())
    if ev.type == "rain":
        return rp.with_pulled(sit, tools)
    if ev.type == "delay":
        return events.late_situation(sit, ev.minutes or events.DEFAULT_MINUTES, at)
    if ev.type in ("waiting", "closed"):
        stop = events._target(sit, ev.place_id, at)
        return events._reopen(sit, stop, at) if stop else sit
    return sit


def _targets(req: t.ReplanIn, sit: rp.Situation) -> list[str]:
    ev = req.event
    if ev.type == "rain":
        return [s.id for s in rp.to_replace(sit)]
    if ev.type in ("waiting", "closed"):
        stop = events._target(sit, ev.place_id, rp._m(ev.at.time()))
        return [stop.id] if stop and stop in sit.movable else []
    sights = [s for s in sit.movable if not is_meal(s.place)]
    return [sights[0].id] if sights else []


def _base(label: str) -> str:
    return label.split(" (")[0]


def _offer(req, bench, drop: list[str], label: str, options: list[t.ReplanOption]) -> None:
    r = bench.make_option(drop=drop, keep_order=True)
    if r["ok"]:
        rp.take(req, bench, [(r["option_id"], label)], options)


def last_resort(req: t.ReplanIn, tools: MockToolbox) -> t.ReplanOut:
    """예약만 남긴 일정. 검사를 못 통과해도 위반을 붙여서 낸다 (예약 시각에 못 가는 건 재계획으로 못 고침)."""
    sit = rp.situation(req, tools)
    if sit is None:
        return t.ReplanOut(options=[])
    day = rp.build(sit, tools, [])
    if isinstance(day, str):
        stops = list(sit.done) + sorted((s for s in sit.todo if s.fixed), key=lambda s: s.start)
        legs = [Leg(mode=sit.trip.mode, minutes=tools.travel_minutes(rp._point(a.place), rp._point(b.place),
                                                                      sit.trip.mode, sit.day.date, a.end))
                for a, b in itertools.pairwise(stops)]
        day = sit.day.model_copy(update={"stops": stops, "legs": legs})
    days = list(req.trip.days)
    days[sit.day_index] = day
    label = rp.with_numbers(sit, day, rp.skipped_meals(sit, day) + "남은 일정 빼고 예약만 남기기")
    return t.ReplanOut(options=[t.ReplanOption(label=label, trip=req.trip.model_copy(update={"days": days}),
                                               changed_stop_ids=rp._changed(sit.day, day),
                                               violations=rp.check(sit, day))])


def fill(req: t.ReplanIn, tools: MockToolbox, out: t.ReplanOut, rerun) -> t.ReplanOut:
    """rerun(squeeze=True) -> 같은 규칙을 머무는 시간 줄여서 다시 돌린 결과."""
    options = list(out.options)
    if len(options) >= ENOUGH or out.status == "no_change":
        return out
    sit = _situation(req, tools)
    if sit is None:
        return out
    targets = _targets(req, sit)
    seen = {tuple((s.place.id, s.start) for s in o.trip.days[sit.day_index].stops) for o in options}

    def add(more: list[t.ReplanOption]) -> None:
        for o in more:
            key = tuple((s.place.id, s.start) for s in o.trip.days[sit.day_index].stops)
            if len(options) < rp.MAX_OPTIONS and key not in seen:
                seen.add(key)
                options.append(o)

    # 1. 머무는 시간 줄여서 (고칠 게 있을 때만). 이미 있는 안과 같은 전략(문구)이면 안 붙인다
    if targets or sit.cut:
        have = {_base(o.label) for o in options}
        add([o for o in rerun(squeeze=True).options if _base(o.label) not in have])
    bench = rp.Workbench(sit, tools)
    meals = {s.id for s in sit.movable if is_meal(s.place)}

    def drop_rest(drop: list[str]) -> None:
        names = ", ".join(s.place.name for s in sit.movable if s.id in drop)
        got: list[t.ReplanOption] = []
        _offer(req, bench, drop, f"{names} 빼고 쉬기", got)
        add(got)

    # 2. 문제 일정 빼고 쉬기. 2개 채우려고 식사를 빼지는 않는다
    if len(options) < ENOUGH and (sights_only := [i for i in targets if i not in meals]):
        drop_rest(sights_only)
    # 3. 0개면: 식사라도 빼고 쉬기 -> 남은 관광지 빼고 마무리 -> 예약만
    if not options and targets and set(targets) & meals:
        drop_rest(targets)
    if not options:
        sights = [s.id for s in sit.movable if not is_meal(s.place)]
        for drop, label in ((sights, "남은 관광지 빼고 마무리"), ([s.id for s in sit.movable], "남은 일정 빼고 예약만 남기기")):
            if not drop or options:
                continue
            got = []
            _offer(req, bench, drop, label, got)
            add(got)
    # 4. 마지막
    if not options:
        add(last_resort(req, tools).options)
    return out.model_copy(update={"options": options})
