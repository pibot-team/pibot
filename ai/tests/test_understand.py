import datetime as dt

import pytest

from app.agent.understand import LLMUnderstander, rule_kind, understand
from app.schemas import tools as t

AT = dt.datetime(2026, 12, 17, 13, 30)
SAGYE = t.LatLng(lat=33.2285, lng=126.3088)


def ask(message, llm=None):
    return understand(t.UnderstandIn(message=message, at=AT, location=SAGYE), llm)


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
    "비행기 몇 시였지", "비자림 가는 길 막혀?", "여기 너무 비싸", "비 그쳤다", "비 안 와",
    "웨이팅 1시간이래", "피곤해", "고마워",
])
def test_none(message):
    assert rule_kind(message) == "none"


def test_rain_event_goes_to_replan_as_is():
    out = ask("비 와")
    assert out.kind == "rain" and out.source == "rule"
    assert out.event == t.TripEvent(type="rain", at=AT, location=SAGYE, message="비 와")


def test_none_has_no_event():
    out = ask("고마워")
    assert out.kind == "none" and out.event is None


class _Parsed:
    def __init__(self, kind):
        self.parsed_output = None if kind is None else type("P", (), {"kind": kind})()


class _Client:
    def __init__(self, kind=None, error=None):
        self.kind, self.error, self.calls = kind, error, []
        self.messages = self

    def parse(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return _Parsed(self.kind)


def test_llm_decides_when_available():
    client = _Client(kind="free_time")
    out = ask("여기서 좀 더 놀다 갈까", LLMUnderstander(client=client))
    assert out.kind == "free_time" and out.source == "llm"
    assert out.event.type == "free_time"
    assert client.calls[0]["messages"] == [{"role": "user", "content": "여기서 좀 더 놀다 갈까"}]


def test_llm_failure_falls_back_to_rule():
    out = ask("비 와", LLMUnderstander(client=_Client(error=RuntimeError("no credit"))))
    assert out.kind == "rain" and out.source == "rule"


def test_llm_empty_result_falls_back_to_rule():
    out = ask("시간 남는데 뭐 하지", LLMUnderstander(client=_Client(kind=None)))
    assert out.kind == "free_time" and out.source == "rule"
