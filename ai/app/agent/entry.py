"""백엔드 API가 호출하는 에이전트 진입점."""

import logging

from app.agent import events, gap, graph, search
from app.agent import replan as replan_
from app.agent import understand as understand_
from app.agent.select import default_selector
from app.agent.validator import check_trip
from app.config import settings
from app.places import all_places
from app.schemas import tools as t
from app.tools import real
from app.tools.mock import MockToolbox
from app.tools.real import RealToolbox

log = logging.getLogger(__name__)


def default_tools() -> MockToolbox:
    # Spring 도구(이동시간·날씨·경로 최적화 등)가 준비되면 HTTP 로 부르는 구현으로 바꾼다.
    # 그 전까지, 그리고 Spring 도구가 실패할 때는 카카오·기상청을 직접 불러 대신 쓴다 (키 있을 때)
    kakao, kma = real.clients()
    return RealToolbox(kakao, kma, places=all_places())


def plan_trip(req: t.TripRequest, tools: MockToolbox | None = None) -> t.PlanTripOut:
    # Anthropic 키가 있으면 LLM 이 장소를 고르고, 없으면 규칙
    return graph.run_planning(req, tools or default_tools(), default_selector())


def replan(req: t.ReplanIn, tools: MockToolbox | None = None) -> t.ReplanOut:
    # 비는 LLM(키 있으면)이 도구를 골라 부르고, 늦음·웨이팅·피곤·문 닫음은 아직 규칙. 빈 시간은 fill-gap
    if req.event.type == "rain":
        return replan_.replan_rain(req, tools or default_tools(), replan_.default_replanner())
    if req.event.type == "free_time":
        raise NotImplementedError
    return events.replan_event(req, tools or default_tools())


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
