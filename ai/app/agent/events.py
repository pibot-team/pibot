"""여행 중 재계획: 늦음·웨이팅·피곤·문 닫음 (#10).

비(replan.py)와 같은 도구(장소 찾기, 순서 다시 짜기, 검사)를 쓰고, 상황마다 고칠 일정만 다르게 고른다.
선택지는 규칙으로 만든다. 지난 일정과 예약은 안 바꾸고, 검사 오류가 있는 선택지는 버린다.
"""

import dataclasses

from app.agent.kinds import is_meal, kind
from app.agent.replan import (
    KIND_NAME,
    MAX_OPTIONS,
    NEARBY_LIMIT,
    Situation,
    Workbench,
    _m,
    _t,
    situation,
    take,
)
from app.schemas import tools as t
from app.schemas.itinerary import Stop
from app.tools.mock import MockToolbox

# 몇 분인지 말 안 하면
DEFAULT_MINUTES = 30
# 피곤할 때 이보다 오래 가야 하는 곳은 뺀다
TIRED_FAR_MINUTES = 25


def _ro(name: str) -> str:
    """이름 뒤 '로/으로'. 받침이 있으면 (ㄹ 빼고) 으로."""
    last = name.rstrip()[-1:] or "a"
    code = ord(last) - 0xAC00
    if 0 <= code < 11172 and code % 28 not in (0, 8):
        return f"{name}으로"
    return f"{name}로"


def _target(sit: Situation, place_id: str | None, at: int) -> Stop | None:
    """말한 장소, 없으면 지금 있는 일정, 없으면 다음 일정. 예약은 못 바꾼다."""
    stops = sit.done + sit.todo
    if place_id:
        stop = next((s for s in stops if s.place.id == place_id), None)
    else:
        cur = sit.done[-1] if sit.done and _m(sit.done[-1].end) > at else None
        stop = cur or (sit.todo[0] if sit.todo else None)
    return stop if stop and not stop.fixed else None


def _reopen(sit: Situation, stop: Stop, at: int) -> Situation:
    """막 도착해서 못 들어간 곳(웨이팅·휴무)은 아직 안 한 일정으로 돌린다."""
    if stop not in sit.done:
        return sit
    done = [s for s in sit.done if s.id != stop.id]
    now = max([at] + [_m(s.end) for s in done])
    return dataclasses.replace(sit, done=done, todo=[stop] + sit.todo, now=now)


def _bench(sit: Situation, tools: MockToolbox) -> Workbench:
    return Workbench(sit, tools)


def _offer(bench: Workbench, label: str, replace=None, drop=None, keep_order=False) -> list[tuple[str, str]]:
    r = bench.make_option(replace, drop, keep_order)
    return [(r["option_id"], label)] if r["ok"] else []


def _swap(bench: Workbench, stop: Stop, label, kinds=None, near: bool = True, skip=(),
          keep_order: bool = False) -> tuple[list, str | None]:
    """stop 을 근처 다른 곳으로. 되는 첫 후보로 (선택지, 고른 장소 id)."""
    cands = bench.find_places(stop.id if near else None, None, indoor_only=False, kinds=kinds)
    for c in cands[:NEARBY_LIMIT]:
        if c["place_id"] in skip:
            continue
        got = _offer(bench, label(c), {stop.id: c["place_id"]}, keep_order=keep_order)
        if got:
            return got, c["place_id"]
    return [], None


# ---------------------------------------------------------------- 상황별

def late_situation(sit: Situation, minutes: int, at: int) -> Situation:
    cur = sit.done[-1] if sit.done and _m(sit.done[-1].end) > at else None
    if cur and not cur.fixed:
        # 지금 있는 곳에서 늦어짐 -> 거기서 더 있다 나온다
        longer = cur.model_copy(update={"end": _t(_m(cur.end) + minutes)})
        done = sit.done[:-1] + [longer]
        return dataclasses.replace(sit, done=done, now=max(sit.now, _m(longer.end)))
    # 길에서 늦어짐
    return dataclasses.replace(sit, now=sit.now + minutes)


def late(sit: Situation, tools: MockToolbox, minutes: int, at: int) -> list[tuple[Workbench, list]]:
    """늦음: 뒤 일정을 밀기 / 한 곳 빼고 원래 시간대로."""
    sit = late_situation(sit, minutes, at)
    bench = _bench(sit, tools)
    picked = _offer(bench, f"뒤 일정 {minutes}분씩 밀기", keep_order=True)
    original_end = _m(sit.day.stops[-1].end) if sit.day.stops else 0
    best = None
    for s in sit.movable:
        if is_meal(s.place):
            continue  # 점심은 남긴다
        r = bench.make_option(drop=[s.id])
        if r["ok"]:
            end = _m(bench.options[r["option_id"]].stops[-1].end)
            gap = abs(end - original_end)
            if best is None or gap < best[0]:
                best = (gap, r["option_id"], s)
    if best:
        picked.append((best[1], f"{best[2].place.name} 빼고 원래 시간대로"))
    return [(bench, picked)]


def waiting(sit: Situation, tools: MockToolbox, minutes: int, at: int, place_id: str | None) -> list:
    """웨이팅: 기다리고 뒤 일정 밀기 / 기다리지 않고 근처 같은 종류로."""
    stop = _target(sit, place_id, at)
    if stop is None:
        return []
    sit = _reopen(sit, stop, at)
    out = []
    wait_sit = dataclasses.replace(sit, now=max(sit.now, at + minutes))
    wait_bench = _bench(wait_sit, tools)
    out.append((wait_bench, _offer(wait_bench, f"{minutes}분 기다리고 뒤 일정 밀기", keep_order=True)))
    bench = _bench(sit, tools)
    kinds = None if is_meal(stop.place) else [kind(stop.place)]
    picked, _ = _swap(bench, stop, lambda c: f"기다리지 않고 근처 {_ro(c['name'])}", kinds)
    out.append((bench, picked))
    return out


def tired(sit: Situation, tools: MockToolbox) -> list:
    """피곤: 다음 곳 대신 근처 카페에서 쉬기 / 먼 곳 빼고 일찍 마무리. 식사·예약은 그대로."""
    bench = _bench(sit, tools)
    sights = [s for s in sit.movable if not is_meal(s.place)]
    if not sights:
        return []
    picked = []
    nxt = sights[0]
    got, _ = _swap(bench, nxt, lambda c: f"{nxt.place.name} 대신 근처 카페 {c['name']}에서 쉬기",
                   ["카페"], near=False, keep_order=True)
    picked += got
    # 들어가는 이동이 긴 곳부터 뺀다
    stops = sit.day.stops
    leg_in = {s.id: (sit.day.legs[i - 1].minutes if i and i - 1 < len(sit.day.legs) else 0)
              for i, s in enumerate(stops)}
    far = [s for s in sights if leg_in.get(s.id, 0) >= TIRED_FAR_MINUTES]
    if not far:
        far = [max(sights, key=lambda s: leg_in.get(s.id, 0))]
    drop = [s.id for s in far]
    names = ", ".join(s.place.name for s in far)
    picked += _offer(bench, f"멀리 있는 {names} 빼고 일찍 마무리", drop=drop)
    return [(bench, picked)]


def closed(sit: Situation, tools: MockToolbox, at: int, place_id: str | None) -> list:
    """문 닫음: 근처 같은 종류 두 곳 / 빼고 다음 일정으로."""
    stop = _target(sit, place_id, at)
    if stop is None:
        return []
    sit = _reopen(sit, stop, at)
    bench = _bench(sit, tools)
    kinds = None if is_meal(stop.place) else [kind(stop.place)]
    name = "식당" if is_meal(stop.place) else KIND_NAME.get(kind(stop.place), kind(stop.place))
    picked, first = _swap(bench, stop, lambda c: f"근처 {name} {_ro(c['name'])} 바꾸기", kinds)
    more, _ = _swap(bench, stop, lambda c: f"근처 {name} {_ro(c['name'])} 바꾸기", kinds, skip={first})
    picked += more
    # 식당은 대신 갈 곳이 있으면 빼는 안은 안 낸다 (그 끼니가 없어진다)
    if not (is_meal(stop.place) and picked):
        picked += _offer(bench, f"{stop.place.name} 빼고 다음 일정으로", drop=[stop.id])
    return [(bench, picked)]


# ---------------------------------------------------------------- 진입

def replan_event(req: t.ReplanIn, tools: MockToolbox, squeeze: bool = False) -> t.ReplanOut:
    ev = req.event
    sit = situation(req, tools)
    if sit is None:
        return t.ReplanOut(options=[])
    sit = dataclasses.replace(sit, squeeze=squeeze)
    at = _m(ev.at.time())
    minutes = ev.minutes or DEFAULT_MINUTES
    if ev.type == "delay":
        runs = late(sit, tools, minutes, at)
    elif ev.type == "waiting":
        runs = waiting(sit, tools, minutes, at, ev.place_id)
    elif ev.type == "tired":
        runs = tired(sit, tools)
    elif ev.type == "closed":
        runs = closed(sit, tools, at, ev.place_id)
    else:
        raise NotImplementedError
    options: list[t.ReplanOption] = []
    for bench, picked in runs:
        take(req, bench, picked, options)
        if len(options) == MAX_OPTIONS:
            break
    return t.ReplanOut(options=options)
