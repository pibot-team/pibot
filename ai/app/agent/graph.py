# select -> arrange -> validate -> (오류 있으면) fix -> select, 최대 3번
# select 는 후보를 만들고 고르기는 selector 에 맡긴다 (규칙 또는 LLM, app/agent/select.py)

import datetime as dt
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.kinds import is_cafe, is_meal, on_island
from app.agent.order import arrange_in_order
from app.agent.rain import RAIN_ORDER
from app.agent.search import search_places
from app.agent.select import DayAsk, Selector, rule_select
from app.agent.validator import check_trip
from app.agent.window import DINNER_AT, LUNCH_AT, day_window
from app.hours.calendar import hours_on
from app.schemas import tools as t
from app.schemas.itinerary import Day, Place, Trip, Violation
from app.tools.mock import MockToolbox, stay_minutes

MAX_REPLAN = 3
AREA_ORDER = ["west", "east", "south", "city"]
# LLM 에게 보여 줄 후보 수 (날짜마다)
SIGHT_CANDIDATES = 20
MEAL_CANDIDATES = 8
CAFE_CANDIDATES = 3


def area_of(place: Place) -> str:
    if place.lng < 126.40:
        return "west"
    if place.lng > 126.75:
        return "east"
    if place.lat < 33.33:
        return "south"
    return "city"


def _dates(req: t.TripRequest) -> list[dt.date]:
    days = (req.end_date - req.start_date).days + 1
    return [req.start_date + dt.timedelta(days=i) for i in range(days)]


def _open_for_dinner(place: Place, date: dt.date) -> bool:
    """저녁(18~19시)에 여는 곳. 영업시간을 모르면 넣어 두고 배치에서 거른다."""
    today = hours_on(place.hours, date)
    return today is None or (today is not False and today.contains(DINNER_AT, dt.time(19, 0)))


def _center(places: list[Place]) -> t.LatLng:
    return t.LatLng(lat=sum(p.lat for p in places) / len(places),
                    lng=sum(p.lng for p in places) / len(places))


def _cut_day(day: Day, stops: list, win) -> Day:
    """끝 시각을 넘는 일정을 뒤에서 잘라 낸 하루. 시각 순이라 잘리는 건 늘 끝쪽이고, 이동도 그만큼만 남긴다."""
    legs = day.legs[: max(0, len(stops) - 1)]
    return day.model_copy(update={"stops": stops, "legs": legs, "start_at": win.start, "end_at": win.end})


class PlanState(TypedDict):
    req: t.TripRequest
    picks: dict[dt.date, list[Place]]
    excluded: set[str]
    trip: Trip | None
    violations: list[Violation]
    attempts: int
    free_only: bool  # 예산 넘은 뒤로는 무료 장소로만 다시 채운다
    # 다시 고를 때 날짜별로 알려 줄 문제 (검사 결과, 넣지 못한 장소)
    feedback: dict[dt.date, list[str]]
    # 순서 모드에서 순서대로 넣다가 못 넣은 장소. 있으면 빼고 다시 고른다
    unplaced: set[str]
    # 규칙 배치(가까운 곳부터)에서 시간이 안 맞아 빠진 장소. 다시 고를 때 제외하고 다른 곳으로 채운다
    dropped: set[str]


def build_planning_graph(tools: MockToolbox, selector: Selector = rule_select,
                         max_replan: int = MAX_REPLAN, rounds: list | None = None):
    """rounds 에 리스트를 넘기면 검사할 때마다 (trip, violations) 를 쌓는다. 평가용"""
    places = tools.all_places()
    by_id = {p.id: p for p in places}

    def candidates(req, area, used, excluded, meal, free_only=False, rainy=False):
        """취향 점수 순. 점수가 같으면 비 올 때 실내 먼저, 영업시간 아는 곳 먼저."""
        query = " ".join(req.preferences)
        hits = search_places(t.SearchPlacesIn(query=query, limit=len(places)), places).hits
        # 다른 날에 이미 넣은 곳과 이름이 같은 곳도 뺀다 (같은 가게가 두 번 들어간 데이터)
        used_names = {by_id[i].name.replace(" ", "") for i in used if i in by_id}
        hits = [
            h for h in hits
            if area_of(h.place) == area
            and h.place.id not in used | excluded
            and h.place.name.replace(" ", "") not in used_names
            and is_meal(h.place) == meal
            and not on_island(h.place)
            and not (free_only and h.place.fee)
        ]
        hits.sort(key=lambda h: (-h.score, RAIN_ORDER[h.place.indoor] if rainy else 0,
                                 h.place.hours is None))
        return [h.place for h in hits]

    def _few_cafes(pool: list[Place]) -> list[Place]:
        # 취향이 '카페'면 후보가 카페로만 차서 관광지가 안 남는다
        cafes = [p for p in pool if is_cafe(p)][:CAFE_CANDIDATES]
        return [p for p in pool if not is_cafe(p) or p in cafes]

    def select(state: PlanState) -> dict:
        req, excluded = state["req"], state["excluded"]
        picks = dict(state["picks"])
        used = {p.id for ps in picks.values() for p in ps}

        asks = []
        for i, date in enumerate(_dates(req)):
            area = AREA_ORDER[i % len(AREA_ORDER)]
            win = day_window(req, date)
            n = win.sights
            keep = [p for p in picks.get(date, []) if p.id not in excluded]
            n_sights = sum(not is_meal(p) for p in keep)
            n_meals = sum(is_meal(p) for p in keep)
            if win.empty or (n_sights >= n and n_meals >= win.lunch + win.dinner):
                picks[date] = keep if not win.empty else []
                continue
            pool = candidates(req, area, used, excluded, meal=False, free_only=state["free_only"])
            rainy = tools.rainy_hours(_center(pool[:SIGHT_CANDIDATES]), date) if pool else set()
            sights = _few_cafes(candidates(req, area, used, excluded, meal=False,
                                           free_only=state["free_only"], rainy=bool(rainy)))[:SIGHT_CANDIDATES]
            all_meals = candidates(req, area, used, excluded, meal=True)
            meals = all_meals[:MEAL_CANDIDATES]
            # 점심 후보와 겹쳐도 된다. 같은 곳을 두 끼 넣지 않는 건 고를 때 막는다
            dinners = [p for p in all_meals if _open_for_dinner(p, date)][:MEAL_CANDIDATES]
            asks.append(DayAsk(date=date, area=area, need_sights=n, need_meal=win.lunch, keep=keep,
                               sights=sights, meals=meals if win.lunch else [], rainy_hours=rainy,
                               feedback=state["feedback"].get(date, []),
                               need_dinner=win.dinner, dinners=dinners if win.dinner else [],
                               start=win.start, end=win.end))

        chosen = selector(req, asks)
        for ask in asks:
            day = []
            for p in chosen.get(ask.date, ask.keep):
                if p.id not in used or p in ask.keep:
                    day.append(p)
                    used.add(p.id)
            picks[ask.date] = day
        return {"picks": picks}

    # LLM 이 순서까지 정하면 그 순서 그대로 시각만 붙인다. 아니면 가까운 곳부터
    ordered = getattr(selector, "ordered", False)

    def arrange(state: PlanState) -> dict:
        req = state["req"]
        days = []
        feedback: dict[dt.date, list[str]] = {}
        unplaced: set[str] = set()
        dropped: set[str] = set()
        for date in _dates(req):
            chosen = state["picks"].get(date, [])
            win = day_window(req, date)
            if win.empty or not chosen:
                days.append(Day(date=date, stops=[], start_at=win.start, end_at=win.end))
                continue
            if ordered and not getattr(selector, "fell_back", False):
                day, skipped = arrange_in_order(tools, date, win.start, chosen, req.start_point, req.mode,
                                                lunch=win.lunch, dinner=win.dinner, end_at=win.end)
                days.append(day.model_copy(update={"start_at": win.start, "end_at": win.end}))
                for p, why in skipped:
                    feedback.setdefault(date, []).append(f"이 순서로는 {p.name} 못 넣음: {why}")
                    unplaced.add(p.id)
                continue
            # 식당은 고른 순서대로 점심, 저녁
            roles = dict(zip([p.id for p in chosen if is_meal(p)],
                             ["lunch"] * win.lunch + ["dinner"] * win.dinner))
            at = {"lunch": LUNCH_AT, "dinner": DINNER_AT}
            stops = [
                t.RouteStop(place=p, stay_minutes=stay_minutes(p), fixed_start=at.get(roles.get(p.id)))
                for p in chosen if not is_meal(p) or p.id in roles
            ]
            out = tools.optimize_route(t.OptimizeRouteIn(
                date=date, start_at=win.start, start_point=req.start_point,
                mode=req.mode, stops=stops,
            ))
            # 식사를 12시·18시에 두려고 시각을 고정했을 뿐 예약은 아니다. 재계획 때 바꿀 수 있게 fixed 를 푼다
            # (fixed 는 사용자가 정말 예약한 일정만. 재계획은 식사를 그 시간대 안에서만 옮긴다)
            # 백엔드 optimize-route 는 끝 시각을 안 받아서, 이날 일정 시간을 넘는 곳은 여기서 뺀다
            kept, cut = [], list(out.unplaced)
            for s in out.day.stops:
                if s.end > win.end or any(k.meal == "dinner" for k in kept):
                    cut.append(s.id)
                elif s.id in roles:
                    kept.append(s.model_copy(update={"fixed": False, "meal": roles[s.id]}))
                else:
                    kept.append(s)
            days.append(_cut_day(out.day, kept, win))
            # 다시 고를 때 다른 곳으로 (같은 곳을 또 고르면 또 안 들어간다)
            dropped |= set(cut)
            if cut:
                names = [p.name for p in chosen if p.id in cut]
                feedback.setdefault(date, []).append(
                    f"시간·영업시간이 안 맞아 넣지 못함: {', '.join(names)}")
        trip = Trip(region=req.region, start_date=req.start_date, end_date=req.end_date,
                    mode=req.mode, budget=req.budget, days=days)
        return {"trip": trip, "feedback": feedback, "unplaced": unplaced, "dropped": dropped}

    def validate(state: PlanState) -> dict:
        trip = state["trip"]
        rainy = {
            day.date: tools.rainy_hours(_center([s.place for s in day.stops]), day.date)
            for day in trip.days if day.stops
        }
        violations = check_trip(trip, rainy)
        if rounds is not None:
            rounds.append((trip, violations))
        return {"violations": violations}

    def fix(state: PlanState) -> dict:
        excluded = set(state["excluded"]) | state["dropped"]
        # 순서 때문에 못 넣은 곳은 장소 탓이 아니라서 제외하지 않고 일정에서만 뺀다 (순서 바꿔 다시 고를 수 있게)
        picks = {d: [p for p in ps if p.id not in state["unplaced"]] for d, ps in state["picks"].items()}
        free_only = state["free_only"]
        feedback = {d: list(msgs) for d, msgs in state["feedback"].items()}
        for v in state["violations"]:
            if v.severity != "error":
                continue
            if v.date:
                feedback.setdefault(v.date, []).append(v.message)
            if v.stop_id:
                excluded.add(v.stop_id)
            elif v.type == "budget":
                free_only = True
                # 식당은 구역마다 하나뿐이라 빼면 점심을 다시 못 채움. 식당 말고 비싼 곳을 뺀다
                chosen = [p for ps in picks.values() for p in ps]
                over = sum(p.fee or 0 for p in chosen) - state["req"].budget
                paid = sorted((p for p in chosen
                               if not is_meal(p) and (p.fee or 0) > 0),
                              key=lambda p: p.fee, reverse=True)
                for p in paid:
                    if over <= 0:
                        break
                    excluded.add(p.id)
                    over -= p.fee
        picks = {d: [p for p in ps if p.id not in excluded] for d, ps in picks.items()}
        return {"picks": picks, "excluded": excluded, "free_only": free_only,
                "feedback": feedback, "attempts": state["attempts"] + 1}

    def route(state: PlanState) -> str:
        errors = [v for v in state["violations"] if v.severity == "error"]
        if (not errors and not state["unplaced"] and not state["dropped"]) or state["attempts"] >= max_replan:
            return END
        return "fix"

    graph = StateGraph(PlanState)
    graph.add_node("select", select)
    graph.add_node("arrange", arrange)
    graph.add_node("validate", validate)
    graph.add_node("fix", fix)
    graph.add_edge(START, "select")
    graph.add_edge("select", "arrange")
    graph.add_edge("arrange", "validate")
    graph.add_conditional_edges("validate", route, ["fix", END])
    graph.add_edge("fix", "select")
    return graph.compile()


def run_planning(req: t.TripRequest, tools: MockToolbox, selector: Selector = rule_select,
                 max_replan: int = MAX_REPLAN, rounds: list | None = None) -> t.PlanTripOut:
    graph = build_planning_graph(tools, selector, max_replan, rounds)
    state = graph.invoke({
        "req": req, "picks": {}, "excluded": set(), "trip": None,
        "violations": [], "attempts": 0, "free_only": False, "feedback": {}, "unplaced": set(), "dropped": set(),
    })
    return t.PlanTripOut(trip=state["trip"], violations=state["violations"])


def build_in_trip_graph():
    raise NotImplementedError
