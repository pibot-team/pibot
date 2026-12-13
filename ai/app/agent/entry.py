"""백엔드 API가 호출하는 에이전트 진입점."""

import logging

from app.agent import confirm, events, fallback, gap, graph, search
from app.agent import replan as replan_
from app.agent import understand as understand_
from app.agent.select import default_selector
from app.agent.validator import check_trip
from app.config import settings
from app.places import all_places
from app.schemas import tools as t
from app.tools import real
from app.tools.budget import default_budget
from app.tools.mock import MockToolbox
from app.tools.plans import PlanBook, default_plan_book
from app.tools.real import RealToolbox
from app.tools.routes import RouteBook

log = logging.getLogger(__name__)


def default_tools(user: str | None = None) -> MockToolbox:
    # Spring 도구(이동시간·날씨·경로 최적화 등)가 준비되면 HTTP 로 부르는 구현으로 바꾼다.
    # 이동시간: 짜고 검사할 땐 보수적 어림, 최종 일정만 카카오로 실시간 확인 (요청마다 새 RouteBook, 저장 안 함)
    kakao, kma = real.clients()
    book = RouteBook(kakao, default_budget(), user)
    return RealToolbox(None, kma, book=book, places=all_places())


def plan_trip(req: t.TripRequest, tools: MockToolbox | None = None, user: str | None = None,
              selector=None, book: PlanBook | None = None) -> t.PlanTripOut:
    # Anthropic 키가 있으면 LLM 이 장소를 고르고, 없으면 규칙. 다 짠 뒤 최종 구간만 카카오로 확인
    # 사용자당 횟수 상한을 먼저 보고, 만든 뒤 토큰·비용을 장부에 남긴다
    book = book or default_plan_book()
    book.check(user)
    tools = tools or default_tools(user)
    selector = selector or default_selector()
    model = getattr(selector, "model", None)
    try:
        out = graph.run_planning(req, tools, selector)
        result = confirm.confirm_trip(req, out.trip, tools)
    except Exception:
        # 실패하면 횟수는 안 깎고 쓴 토큰만 남긴다
        book.record(user, model, getattr(selector, "usage", {}), ok=False)
        raise
    row = book.record(user, model, getattr(selector, "usage", {}))
    log.info("일정 만들기 비용 %.4f달러 (입력 %d, 출력 %d)", row["dollars"], row["input"], row["output"])
    return result


def _rules(req: t.ReplanIn, tools: MockToolbox, squeeze: bool = False) -> t.ReplanOut:
    # 재계획 선택지는 전부 규칙으로 만든다 (비도). LLM 도구 루프는 느리고(최대 30초대) 전략이 한쪽으로 몰려서 안 쓴다.
    if req.event.type == "rain":
        return replan_.replan_rain(req, tools, squeeze=squeeze)
    if req.event.type == "free_time":
        # 빈 시간은 fill-gap
        raise NotImplementedError
    return events.replan_event(req, tools, squeeze=squeeze)


def _options(req: t.ReplanIn, tools: MockToolbox) -> t.ReplanOut:
    # 모자라면 대체 사다리 (머무는 시간 줄이기 -> 빼고 쉬기 -> 마무리). 선택지 0개는 안 낸다
    out = _rules(req, tools)
    return fallback.fill(req, tools, out, lambda squeeze: _rules(req, tools, squeeze))


def replan(req: t.ReplanIn, tools: MockToolbox | None = None, user: str | None = None) -> t.ReplanOut:
    tools = tools or default_tools(user)
    out = _options(req, tools)
    # 선택지마다 남은 구간을 카카오로 확인. 깨지면 고치거나 빼고, 실제값을 고정한 채 한 번 더 만든다
    out = confirm.confirm_options(req, out, tools, again=lambda: _options(req, tools))
    if not out.options and out.status != "no_change":
        # 확인에서 다 빠졌으면 예약만 남긴 일정 (못 피하는 위반은 표시)
        last = fallback.last_resort(req, tools)
        out = confirm.confirm_options(req, last, tools, again=lambda: t.ReplanOut(options=[])) if last.options else last
        out = out if out.options else last
    return out


def understand(req: t.UnderstandIn) -> t.UnderstandOut:
    # Anthropic 키가 있으면 LLM 이 분류, 없거나 실패하면 단어 규칙
    return understand_.understand(req, understand_.default_understander())


def fill_gap(req: t.FillGapIn, tools: MockToolbox | None = None) -> t.FillGapOut:
    return gap.fill_gap(req, tools or default_tools())


def search_places(req: t.SearchPlacesIn) -> t.SearchPlacesOut:
    if settings.database_url and settings.gemini_api_key:
        try:
            import psycopg

            from app.rag import search as rag
            from app.rag.embedders import get_embedder

            with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
                return rag.search(req, conn, get_embedder("gemini-embedding-001"))
        except Exception as e:  # noqa: BLE001  DB·임베딩이 안 되면 글자 맞추기로
            log.warning("벡터 검색 실패, 글자 맞추기로 대신: %s", type(e).__name__)
    return search.search_places(req, all_places())


def validate_trip(req: t.ValidateTripIn) -> t.ValidateTripOut:
    rainy = {d: set(hours) for d, hours in req.rainy_hours_by_date.items()}
    return t.ValidateTripOut(violations=check_trip(req.trip, rainy))
