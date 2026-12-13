import datetime as dt
from types import SimpleNamespace

from app.agent.graph import run_planning
from app.agent.select import LLMSelector, _Picks, default_selector, prompt, rule_select
from app.schemas import tools as t
from app.tools.mock import MockToolbox

START = dt.date(2026, 11, 3)


def req(days=1, **kw):
    return t.TripRequest(region="jeju", start_date=START,
                         end_date=START + dt.timedelta(days=days - 1), **kw)


class FakeClient:
    """messages.parse 만 흉내. pick(prompt) 가 {날짜: [id]} 를 돌려준다."""

    def __init__(self, pick):
        self.pick = pick
        self.prompts = []
        self.messages = self

    def parse(self, model, max_tokens, messages, output_format):
        text = messages[0]["content"]
        self.prompts.append(text)
        days = [{"date": d, "place_ids": ids} for d, ids in self.pick(text).items()]
        return SimpleNamespace(parsed_output=_Picks(days=days),
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def candidate_ids(text, section):
    """프롬프트에서 '관광지 후보:' 또는 '식당 후보:' 아래 id 목록."""
    lines = text.splitlines()
    start = lines.index(section) + 1
    out = []
    for line in lines[start:]:
        if " | " not in line:
            break
        out.append(line.split(" | ")[0])
    return out


def test_without_key_uses_rules():
    assert default_selector() is rule_select


def test_llm_picks_from_candidates_only():
    def pick(text):
        sights = candidate_ids(text, "관광지 후보:")
        meals = candidate_ids(text, "식당 후보:")
        # 마지막 후보들을 고르고, 없는 id 하나를 섞는다
        return {START.isoformat(): ["없는-id", *sights[-4:], meals[-1]]}

    sel = LLMSelector(ordered=False, client=FakeClient(pick))
    out = run_planning(req(), MockToolbox(), sel, max_replan=0)
    ids = [s.place.id for s in out.trip.days[0].stops]
    assert "없는-id" not in ids
    assert any(s.place.category == "음식점" for s in out.trip.days[0].stops)
    assert sel.calls == 1


def test_fills_with_rules_when_llm_picks_too_few():
    sel = LLMSelector(ordered=False, client=FakeClient(lambda text: {START.isoformat(): []}))
    llm = run_planning(req(), MockToolbox(), sel, max_replan=0)
    rule = run_planning(req(), MockToolbox(), rule_select, max_replan=0)
    assert [s.place.id for s in llm.trip.days[0].stops] == [s.place.id for s in rule.trip.days[0].stops]
    assert sel.filled > 0


def test_llm_error_falls_back_to_rules():
    class Broken:
        messages = None

    out = run_planning(req(), MockToolbox(), LLMSelector(ordered=False, client=Broken()), max_replan=0)
    assert out.trip.days[0].stops


def outdoor_ids(text):
    lines = text.splitlines()
    start = lines.index("관광지 후보:") + 1
    return [line.split(" | ")[0] for line in lines[start:]
            if " | " in line and line.split(" | ")[3] == "outdoor"]


def test_rain_puts_indoor_candidates_first():
    client = FakeClient(lambda text: {START.isoformat(): []})
    run_planning(req(), MockToolbox(rain={"west": set(range(9, 20))}), LLMSelector(ordered=False, client=client),
                 max_replan=0)
    rows = [line.split(" | ") for line in client.prompts[0].splitlines() if line.count(" | ") == 6]
    indoor = [r[3] for r in rows if r[2] != "음식점"]
    assert indoor and indoor[0] != "outdoor"


def test_rain_and_feedback_reach_the_prompt():
    # 서쪽 하루 종일 비. 일부러 실외만 고르면 검사에 걸려서 다시 고르게 된다
    client = FakeClient(lambda text: {START.isoformat(): outdoor_ids(text)[:4]
                                      + candidate_ids(text, "식당 후보:")[:1]})
    run_planning(req(), MockToolbox(rain={"west": set(range(9, 20))}), LLMSelector(ordered=False, client=client))
    assert "비 예보: 9시~20시" in client.prompts[0]
    assert len(client.prompts) > 1
    assert "문제:" in client.prompts[1] and "유지:" in client.prompts[1]


def test_prompt_marks_unknown_hours():
    place = MockToolbox().all_places()[0].model_copy(update={"hours": None})
    from app.agent.select import DayAsk
    text = prompt(req(), [DayAsk(date=START, area="west", need_sights=3, need_meal=False,
                                 keep=[], sights=[place], meals=[])])
    assert "hours=?" in text


def test_llm_error_in_order_mode_keeps_lunch():
    # 실제 쓰는 설정(순서까지 LLM). 실패하면 순서도 규칙으로 붙여야 점심이 안 빠진다
    class Broken:
        messages = None

    from app.agent.kinds import is_meal

    out = run_planning(req(days=3), MockToolbox(), LLMSelector(client=Broken()))
    for day in out.trip.days:
        meals = [s for s in day.stops if is_meal(s.place)]
        assert meals and dt.time(11) <= meals[0].start <= dt.time(14, 30), day.date


def test_same_name_meal_not_picked_twice():
    # 같은 가게가 데이터에 두 번 들어간 경우 (이름 같고 id 다름). 점심·저녁에 같은 곳이 나오면 안 된다
    from app.agent.select import DayAsk
    from app.schemas.itinerary import Place

    a = Place(id="m1", name="해오름", lat=33.461, lng=126.933, category="음식점")
    b = Place(id="m2", name="해오름", lat=33.464, lng=126.931, category="음식점")
    c = Place(id="m3", name="표선 해녀의집", lat=33.33, lng=126.84, category="음식점")
    ask = DayAsk(date=START, area="east", need_sights=0, need_meal=True, keep=[], sights=[],
                 meals=[a, b, c], need_dinner=True, dinners=[a, b, c])
    picked = rule_select(req(), [ask])[START]
    assert [p.id for p in picked] == ["m1", "m3"]
