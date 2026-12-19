import datetime as dt

import pytest

from app.agent import graph, replan
from app.agent.understand import LLMUnderstander, _Read, answer, rule_kind, understand
from app.sample import load_places
from app.schemas import tools as t
from app.schemas.itinerary import Place
from app.tools.mock import MockToolbox

AT = dt.datetime(2026, 11, 3, 11, 30)
WEST = t.LatLng(lat=33.39, lng=126.24)
GALLERY = Place(id="t-gallery", name="한림 실내 전시관", lat=33.40, lng=126.26, category="문화시설",
                indoor="indoor", typical_stay_minutes=60)


@pytest.fixture(scope="module")
def trip():
    # 서쪽 하루: 아르떼(10시) → 갈치조림(12시, 예약) → 협재(실외) → 한림공원 → 새별오름(실외)
    req = t.TripRequest(region="jeju", start_date="2026-11-03", end_date="2026-11-03", pace="relaxed")
    return graph.run_planning(req, MockToolbox()).trip


@pytest.fixture(scope="module")
def options(trip):
    # 0: 근처 실내 (샘플 오션뷰 카페), 1: 다른 종류 실내 (한림 실내 전시관)
    tools = MockToolbox(rain={"west": {13, 14}}, places=(*load_places(), GALLERY))
    event = t.TripEvent(type="rain", at=AT, location=WEST)
    out = replan.replan_rain(t.ReplanIn(trip=trip, event=event), tools).options
    assert [o.label.split(" (이동")[0] for o in out] == ["비 맞는 곳을 근처 실내로 바꾸기", "비 맞는 협재해수욕장, 새별오름 빼고 여유 있게",
                                      "다른 종류 실내로 바꾸기"]
    # 여기선 고르는 말 이해만 본다. 바꾸는 안 두 개(카페, 전시관)만 보여 준 것으로
    return [out[0], out[2]]


def ask(message, trip=None, options=(), llm=None, at=AT, history=()):
    req = t.UnderstandIn(message=message, at=at, location=WEST, trip=trip, shown_options=list(options),
                         history=list(history))
    return understand(req, llm)


# ---------------------------------------------------------------- 새 상황

@pytest.mark.parametrize("message", [
    "비 와", "비와", "비가 와요", "비 오네", "갑자기 비가 엄청 쏟아져", "빗방울 떨어진다",
    "소나기 내림", "비 때문에 못 걷겠어",
])
def test_rain(message):
    assert rule_kind(message) == "rain"


@pytest.mark.parametrize("message", [
    "시간 남는데 뭐 하지", "시간이 좀 비네", "일찍 끝났어 어디 갈까", "할 게 없어", "심심해",
])
def test_free_time(message):
    assert rule_kind(message) == "free_time"


@pytest.mark.parametrize("message", [
    "비행기 몇 시였지", "비자림 가는 길 막혀?", "여기 너무 비싸", "비 그쳤다", "비 안 와", "웨이팅 있어?", "고마워",
])
def test_none(message):
    assert rule_kind(message) == "none"


@pytest.mark.parametrize("message, kind, minutes", [
    ("30분 늦을 것 같아", "delay", 30), ("차 막혀서 늦어", "delay", None), ("늦잠 잤어", "delay", None),
    ("한 시간 반 늦어질 듯", "delay", 90), ("1시간 10분 늦었어", "delay", 70),
    ("웨이팅 40분이래", "waiting", 40), ("줄이 엄청 길어", "waiting", None), ("대기 1시간이래", "waiting", 60),
    ("피곤해", "tired", None), ("다리 아파 좀 쉬고 싶어", "tired", None), ("너무 지쳤다", "tired", None),
    ("문 닫았어", "closed", None), ("오늘 휴무래", "closed", None), ("영업 안 하네", "closed", None),
])
def test_trip_events(message, kind, minutes):
    assert rule_kind(message) == kind
    out = ask(message)
    assert out.kind == kind and out.event.type == kind and out.event.minutes == minutes


def test_closing_question_is_not_closed(trip):
    assert ask("여기 몇 시에 문 닫아?", trip).kind == "question"


def test_waiting_and_closed_point_at_place(trip):
    here = trip.days[0].stops[1]  # 11:30 이면 다음 일정
    out = ask("웨이팅 40분이래", trip)
    assert out.event.place_id == here.place.id and out.event.minutes == 40
    named = trip.days[0].stops[-1].place
    out = ask(f"{named.name} 문 닫았대", trip)
    assert out.kind == "closed" and out.event.place_id == named.id


def test_rain_event_goes_to_replan_as_is():
    out = ask("비 와")
    assert out.kind == "rain" and out.source == "rule"
    assert out.event == t.TripEvent(type="rain", at=AT, location=WEST, message="비 와")


def test_none_has_no_event():
    out = ask("고마워")
    assert out.kind == "none" and out.event is None


# ---------------------------------------------------------------- 선택지 보여 준 뒤

@pytest.mark.parametrize("message, index", [
    ("첫 번째로 할게", 0), ("1번", 0), ("두 번째가 낫다", 1), ("마지막 거", 1),
    ("전시관 좋다", 1), ("오션뷰 카페로 가자", 0),
])
def test_choose(trip, options, message, index):
    out = ask(message, trip, options)
    assert out.kind == "choose" and out.option_index == index


def test_yes_picks_the_only_option(trip, options):
    assert ask("그걸로 하자", trip, options[:1]).option_index == 0
    # 둘 중 어느 건지 모르면 고르지 않는다
    assert ask("그걸로 하자", trip, options).kind != "choose"


@pytest.mark.parametrize("message", ["그냥 원래대로 갈래", "안 바꿀래", "취소"])
def test_keep(trip, options, message):
    assert ask(message, trip, options).kind == "keep"


def test_revise_kind_swap(trip, options):
    out = ask("전시관 말고 카페 같은 데", trip, options)
    assert out.kind == "revise"
    assert out.wish.avoid_place_ids == ["t-gallery"]
    assert out.wish.want_kinds == ["카페"] and not out.wish.closer
    assert out.event.type == "rain" and out.wish.text == "전시관 말고 카페 같은 데"


def test_revise_by_kind_word(trip, options):
    out = ask("박물관 이런 거 말고 체험할 수 있는 데", trip, options)
    assert out.wish.avoid_place_ids == ["t-gallery"] and out.wish.want_kinds == ["레포츠"]


def test_revise_too_far_avoids_all_shown(trip, options):
    out = ask("너무 멀어", trip, options)
    assert out.kind == "revise" and out.wish.closer
    assert set(out.wish.avoid_place_ids) == {"sample-r04", "t-gallery"}


def test_revise_without_options_names_trip_place(trip):
    out = ask("협재 말고 다른 데", trip)
    assert out.kind == "revise" and out.wish.avoid_place_ids == ["jeju-013"]


def test_wish_feeds_replan(trip, options):
    out = ask("전시관 말고 카페 같은 데", trip, options)
    tools = MockToolbox(rain={"west": {13, 14}}, places=(*load_places(), GALLERY))
    again = replan.replan_rain(t.ReplanIn(trip=trip, event=out.event, wish=out.wish), tools).options
    assert again and again[0].label.split(" (이동")[0] == "카페 쪽으로 바꾸기"
    for o in again:
        stops = o.trip.days[0].stops
        assert "t-gallery" not in {s.place.id for s in stops}
        # 뺀 곳과 같은 종류(문화시설)는 다른 안에도 다시 안 들어온다
        assert not [s for s in stops if s.id in o.changed_stop_ids and s.place.category == "문화시설"]


# ---------------------------------------------------------------- 질문

def test_question_parking_named(trip):
    out = ask("한림공원 주차돼?", trip)
    assert out.kind == "question" and out.place_id == "jeju-014"
    assert out.answer == "한림공원 주차장 있어요."


def test_question_there_means_current_or_next(trip):
    # 11:30 엔 일정 사이 -> 다음 일정(갈치조림)
    out = ask("거기 몇 시까지 해?", trip)
    assert out.place_id == "sample-r05" and "열어요" in out.answer


def test_question_fee(trip):
    assert ask("아르떼뮤지엄 입장료 얼마야", trip).answer == (
        "아르떼뮤지엄 제주 입장료는 17,000원이에요. 바뀌었을 수 있으니 가기 전에 확인해 주세요.")


def test_answers_never_guess():
    blank = Place(id="x", name="모르는 곳", lat=33.4, lng=126.5)
    day = dt.date(2026, 11, 3)
    assert "확인이 안 돼요" in answer(blank, "hours", day)
    assert "확인이 안 돼요" in answer(blank, "parking", day)
    assert "확인이 안 돼요" in answer(blank, "fee", day)
    closed = blank.model_copy(update={"closed_weekdays": [day.weekday()]})
    assert "쉬는 날" in answer(closed, "hours", day)
    assert "모르겠어요" in answer(None, "hours", day)


# ---------------------------------------------------------------- LLM

class _Client:
    def __init__(self, read=None, error=None):
        self.read, self.error, self.calls = read, error, []
        self.messages = self

    def parse(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return type("R", (), {"parsed_output": self.read})()


def test_llm_sees_options_history_and_trip(trip, options):
    # LLM 은 1번부터 매긴 목록을 보고 번호로 답한다 (전시관 = 2번 = 코드의 1)
    client = _Client(_Read(kind="choose", option_index=2))
    history = [t.ChatTurn(role="pibot", text="두 가지 있어요"), t.ChatTurn(role="user", text="전시관 괜찮다")]
    out = ask("아까 말한 그거로", trip, options, LLMUnderstander(client=client), history=history)
    assert out.kind == "choose" and out.option_index == 1 and out.source == "llm"
    content = client.calls[0]["messages"][0]["content"]
    assert "2 | 다른 종류 실내로 바꾸기" in content
    assert "t-gallery 한림 실내 전시관" in content and "사용자: 전시관 괜찮다" in content and "협재해수욕장" in content


def test_llm_bad_index_falls_back_to_rule(trip, options):
    out = ask("첫 번째로", trip, options, LLMUnderstander(client=_Client(_Read(kind="choose", option_index=7))))
    assert out.kind == "choose" and out.option_index == 0 and out.source == "rule"


def test_llm_unknown_place_ids_are_dropped(trip, options):
    read = _Read(kind="revise", avoid_place_ids=["t-gallery", "made-up"], want_kinds=["카페"])
    out = ask("전시관 말고 카페", trip, options, LLMUnderstander(client=_Client(read)))
    assert out.wish.avoid_place_ids == ["t-gallery"]


def test_llm_question_answer_comes_from_data(trip):
    read = _Read(kind="question", place_id="jeju-013", topic="parking")
    out = ask("거기 주차 돼?", trip, llm=LLMUnderstander(client=_Client(read)))
    assert out.answer == "협재해수욕장 주차장 있어요."


def test_llm_failure_falls_back_to_rule():
    out = ask("비 와", llm=LLMUnderstander(client=_Client(error=RuntimeError("no credit"))))
    assert out.kind == "rain" and out.source == "rule"


def test_answers_always_open_and_parking_note():
    from app.hours.model import Hours, HoursRule

    day = dt.date(2026, 11, 3)
    beach = Place(id="b", name="사계해변", lat=33.2, lng=126.3,
                  hours=Hours(status="known", rules=[HoursRule(open=dt.time(0), close=dt.time(23, 59))]))
    assert answer(beach, "hours", day) == "사계해변은(는) 늘 열려 있어요."
    cafe = Place(id="c", name="카페", lat=33.2, lng=126.3, parking=True, parking_note="무료")
    assert answer(cafe, "parking", day) == "카페 주차장 있어요. (무료)"


def test_short_yes_only_when_short():
    from app.agent.understand import SHORT_YES, YES

    for yes in ["좋아", "응 좋아", "좋아요!", "콜"]:
        assert SHORT_YES.match(yes), yes
    for no in ["오늘 날씨 좋다", "여기 경치 좋네", "콜라 마시고 싶다"]:
        assert not SHORT_YES.match(no) and not YES.search(no), no


def test_llm_format_error_retried_once(trip):
    # 형식이 틀린 답(목록에 없는 값 등)은 한 번 더 묻고, 그래도 틀리면 규칙으로
    class Flaky(_Client):
        def parse(self, **kw):
            self.calls.append(kw)
            if len(self.calls) == 1:
                raise ValueError("잘린 답")
            return type("R", (), {"parsed_output": self.read})()

    client = Flaky(_Read(kind="tired"))
    out = ask("힘들어", trip, llm=LLMUnderstander(client=client))
    assert out.kind == "tired" and out.source == "llm" and len(client.calls) == 2
    always = _Client(error=ValueError("잘린 답"))
    out = ask("피곤해", trip, llm=LLMUnderstander(client=always))
    assert out.source == "rule" and len(always.calls) == 2
