# select -> arrange -> validate -> (오류 있으면) fix -> select, 최대 3번
# select 는 후보를 만들고 고르기는 selector 에 맡긴다 (규칙 또는 LLM, app/agent/select.py)

import datetime as dt
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.kinds import is_cafe, is_meal, on_chuja
from app.agent.order import arrange_in_order
from app.agent.rain import RAIN_ORDER
from app.agent.search import search_places
from app.agent.select import DayAsk, Selector, rule_select
from app.agent.validator import check_trip
from app.schemas import tools as t
from app.schemas.itinerary import Place, Trip, Violation
from app.tools.mock import MockToolbox, stay_minutes

MAX_REPLAN = 3
DAY_START = dt.time(9, 30)
LUNCH_AT = dt.time(12, 0)
SIGHTS_PER_DAY = {"relaxed": 3, "normal": 4, "packed": 5}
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


def _center(places: list[Place]) -> t.LatLng:
    return t.LatLng(lat=sum(p.lat for p in places) / len(places),
                    lng=sum(p.lng for p in places) / len(places))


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


def build_planning_graph(tools: MockToolbox, selector: Selector = rule_select,
                         max_replan: int = MAX_REPLAN, rounds: list | None = None):
    """rounds 에 리스트를 넘기면 검사할 때마다 (trip, violations) 를 쌓는다. 평가용"""
    places = tools.all_places()

    def candidates(req, area, used, excluded, meal, free_only=False, rainy=False):
        """취향 점수 순. 점수가 같으면 비 올 때 실내 먼저, 영업시간 아는 곳 먼저."""
        query = " ".join(req.preferences)
        hits = search_places(t.SearchPlacesIn(query=query, limit=len(places)), places).hits
        hits = [
            h for h in hits
            if area_of(h.place) == area
            and h.place.id not in used | excluded
            and is_meal(h.place) == meal
            and not on_chuja(h.place)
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
        n = SIGHTS_PER_DAY[req.pace]

        asks = []
        for i, date in enumerate(_dates(req)):
            area = AREA_ORDER[i % len(AREA_ORDER)]
            keep = [p for p in picks.get(date, []) if p.id not in excluded]
            n_sights = sum(not is_meal(p) for p in keep)
            has_meal = any(is_meal(p) for p in keep)
            if n_sights >= n and has_meal:
                picks[date] = keep
                continue
            pool = candidates(req, area, used, excluded, meal=False, free_only=state["free_only"])
            rainy = tools.rainy_hours(_center(pool[:SIGHT_CANDIDATES]), date) if pool else set()
            sights = _few_cafes(candidates(req, area, used, excluded, meal=False,
                                           free_only=state["free_only"], rainy=bool(rainy)))[:SIGHT_CANDIDATES]
            meals = candidates(req, area, used, excluded, meal=True)[:MEAL_CANDIDATES]
            asks.append(DayAsk(date=date, area=area, need_sights=n, need_meal=True, keep=keep,
                               sights=sights, meals=meals, rainy_hours=rainy,
                               feedback=state["feedback"].get(date, [])))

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
        for date, chosen in state["picks"].items():
            if ordered and not getattr(selector, "fell_back", False):
                day, skipped = arrange_in_order(tools, date, DAY_START, chosen, req.start_point, req.mode)
                days.append(day)
                for p, why in skipped:
                    feedback.setdefault(date, []).append(f"이 순서로는 {p.name} 못 넣음: {why}")
                    unplaced.add(p.id)
                continue
            stops = [
                t.RouteStop(place=p, stay_minutes=stay_minutes(p),
                            fixed_start=LUNCH_AT if is_meal(p) else None)
                for p in chosen
            ]
            out = tools.optimize_route(t.OptimizeRouteIn(
                date=date, start_at=DAY_START, start_point=req.start_point,
                mode=req.mode, stops=stops,
            ))
            # 점심을 12시에 두려고 시각을 고정했을 뿐 예약은 아니다. 재계획 때 바꿀 수 있게 fixed 를 푼다
            # (fixed 는 사용자가 정말 예약한 일정만. 재계획은 점심을 점심 시간 안에서만 옮긴다)
            day = out.day.model_copy(update={"stops": [s.model_copy(update={"fixed": False}) if is_meal(s.place) else s
                                                       for s in out.day.stops]})
            days.append(day)
            if out.unplaced:
                names = [p.name for p in chosen if p.id in out.unplaced]
                feedback.setdefault(date, []).append(
                    f"시간·영업시간이 안 맞아 넣지 못함: {', '.join(names)}")
        trip = Trip(region=req.region, start_date=req.start_date, end_date=req.end_date,
                    mode=req.mode, budget=req.budget, days=days)
        return {"trip": trip, "feedback": feedback, "unplaced": unplaced}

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
        excluded = set(state["excluded"])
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
        if (not errors and not state["unplaced"]) or state["attempts"] >= max_replan:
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
        "violations": [], "attempts": 0, "free_only": False, "feedback": {}, "unplaced": set(),
    })
    return t.PlanTripOut(trip=state["trip"], violations=state["violations"])


def build_in_trip_graph():
    raise NotImplementedError
