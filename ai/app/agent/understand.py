"""채팅 한 줄을 여행 중 상황으로 알아듣기.

지금은 비, 빈 시간 두 가지만 본다 (처리할 수 있는 것만). 나머지는 none.
LLM 은 분류만 하고, 상황 값(시각·위치)은 요청 그대로 쓴다. 키가 없거나 실패하면 단어 규칙으로.
"""

import logging
import re
from typing import Literal

from pydantic import BaseModel

from app.config import settings
from app.schemas import tools as t

log = logging.getLogger(__name__)

Kind = Literal["rain", "free_time", "none"]

# "비행기", "비자림", "비싸" 같은 말과 안 헷갈리게 비 뒤에 오는 말까지 본다
RAIN = re.compile(r"비\s*(가|와|오|옴|온|내|쏟|많이|엄청|너무|맞|때문)|빗(방울|줄기|길)|소나기|폭우|장대비|우산|장마")
NOT_RAIN = re.compile(r"비\s*(안|그쳤|그침|멈췄|그치)|비\s*(가\s*)?(안\s*(와|오|옴)|그쳤)")
FREE_TIME = re.compile(
    r"시간\s*(이\s*)?(좀\s*|많이\s*)?(남|비|떠|여유)|할\s*(게|거)\s*없|(뭐|머)\s*하지|심심|일찍\s*(끝|나왔|나옴)|어디\s*(더\s*)?(갈까|가지)|더\s*갈\s*(데|곳)"
)

INSTRUCTIONS = """제주 렌터카 여행 중인 사용자가 여행 도우미 채팅에 보낸 한 줄을 분류한다.

- rain: 지금 비가 오거나 곧 온다고 말함 ("비 와", "빗방울 떨어진다", "소나기 쏟아져")
- free_time: 다음 일정까지 시간이 남아서 갈 곳을 찾음 ("시간 남는데 뭐 하지", "일찍 끝났어")
- none: 그 밖의 모든 말. 비가 그쳤다, 비 안 온다, 웨이팅, 늦어짐, 피곤함, 휴무, 질문, 잡담도 none

애매하면 none."""


class _Kind(BaseModel):
    kind: Kind


def rule_kind(message: str) -> Kind:
    if NOT_RAIN.search(message):
        return "free_time" if FREE_TIME.search(message) else "none"
    if RAIN.search(message):
        return "rain"
    if FREE_TIME.search(message):
        return "free_time"
    return "none"


class LLMUnderstander:
    def __init__(self, model: str = "claude-haiku-5-5", client=None):
        self.model = model
        self.client = client

    def _client(self):
        if self.client is None:
            import anthropic

            self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None)
        return self.client

    def __call__(self, message: str) -> Kind:
        res = self._client().messages.parse(
            model=self.model, max_tokens=50, system=INSTRUCTIONS,
            messages=[{"role": "user", "content": message}],
            output_format=_Kind,
        )
        if res.parsed_output is None:
            raise ValueError("분류 결과 없음")
        return res.parsed_output.kind


def default_understander():
    return LLMUnderstander() if settings.anthropic_api_key else None


def understand(req: t.UnderstandIn, llm=None) -> t.UnderstandOut:
    source = "rule"
    kind = None
    if llm is not None:
        try:
            kind, source = llm(req.message), "llm"
        except Exception as e:  # noqa: BLE001  LLM 이 안 되면 규칙으로
            log.warning("채팅 분류 실패, 규칙으로: %s", type(e).__name__)
    if kind is None:
        kind = rule_kind(req.message)
    event = None
    if kind != "none":
        event = t.TripEvent(type=kind, at=req.at, location=req.location, message=req.message)
    return t.UnderstandOut(kind=kind, event=event, source=source)
