"""입장료 원문을 정리한다. LLM 은 원문을 옮기기만 하고, 원문에 없는 금액은 버린다.

예산 계산용이 아니라 장소 정보로 보여 주는 값이다.
"""

import re
from typing import Literal

from pydantic import BaseModel

from app.config import settings

MODEL = "claude-haiku-5-5"
MAX_ITEMS = 4

INSTRUCTIONS = """제주 관광지의 입장료 원문을 정해진 형식으로 옮긴다.

규칙
1. 원문에 없는 건 쓰지 않는다. 상식으로 채우지 않는다.
2. kind
   - free: 입장이 무료 (체험료·배삯이 따로 있어도 입장이 무료면 free)
   - paid: 들어가거나 관람하는 데 내는 요금이 있음
   - program: 입장료는 안 적혀 있고 체험·투어·카트 같은 이용 요금이나 뱃삯(왕복·편도)만 있음
   - unknown: 금액도 무료도 알 수 없음 (전화 문의, 체험별 상이 등)
3. items 는 개인이 정가로 내는 요금만, 원문 순서대로 최대 4개.
   단체·제주도민·할인·연간권은 넣지 않는다. 입장권과 묶음 상품이 같이 있으면 입장권만 넣는다.
   1년권과 당일권이 있으면 당일권을 넣는다. 정상가와 시즌 할인가가 있으면 정상가를 넣고 label 을 "정상가" 로 쓴다.
   paid 에서 요금 종류가 여럿이면(통합권·선택권, 온천·수영장, 평일·주말) 첫 종류만 넣고
   label 앞에 종류를 쓴다. 예: "통합관람료 어른".
   program 은 체험·배마다 label 에 이름을 꼭 쓴다. 예: "감귤체험", "왕복 대인".
4. label 은 원문의 대상 이름 그대로. 같은 금액인 대상은 한 항목에 "청소년·어린이" 처럼 붙인다.
   대상도 이름도 안 적혀 있고 금액 하나뿐일 때만 빈 문자열.
5. won 은 원 단위 숫자. 범위면 won 은 낮은 값, won_max 는 높은 값. 범위가 아니면 won_max 는 null.
   한 사람 정가 어른 요금이면 adult 를 true.
6. extra 는 따로 내는 돈이 있을 때만 금액 없이 짧게 (예: "체험료 별도", "뱃삯 별도"). 없으면 null.
   할인, 무료 대상, 문의 안내는 쓰지 않는다.
"""


class FeeItem(BaseModel):
    label: str
    won: int
    won_max: int | None
    adult: bool


class FeeOutput(BaseModel):
    kind: Literal["free", "paid", "program", "unknown"]
    items: list[FeeItem]
    extra: str | None


class Fee(BaseModel):
    # 어른 한 명 입장료. 무료면 0, 모르거나 범위거나 체험 요금뿐이면 None
    won: int | None = None
    note: str | None = None


def rule_parse(text: str) -> Fee | None:
    """'무료' 한마디면 LLM 을 부르지 않는다."""
    return Fee(won=0) if text.strip() == "무료" else None


def _amounts(text: str) -> set[int]:
    return {int(n.replace(",", "")) for n in re.findall(r"\d{1,3}(?:,\d{3})+|\d+", text)}


def _price(item: FeeItem) -> str:
    price = f"{item.won:,}~{item.won_max:,}원" if item.won_max else f"{item.won:,}원"
    # 대상끼리는 가운뎃점으로 묶어서 항목을 나누는 쉼표와 헷갈리지 않게
    label = re.sub(r"\s*[,/・]\s*", "·", item.label.strip())
    return f"{label} {price}".strip()


def to_fee(out: FeeOutput, text: str) -> Fee:
    """LLM 출력을 원문과 맞춰 본다. 금액 하나라도 원문에 없으면 미확인."""
    if out.kind == "unknown":
        return Fee()
    extra = out.extra.strip() if out.extra else None
    if extra and re.search(r"\d", extra):
        extra = None
    if out.kind == "free":
        # 원문에 무료라는 말이 없으면 믿지 않는다
        return Fee(won=0, note=extra) if "무료" in text else Fee()
    source = _amounts(text)
    if not out.items or any(i.won not in source or (i.won_max and i.won_max not in source) for i in out.items):
        return Fee()
    for i in out.items:
        # "입장료는 입장료 6,000원" 이 되지 않게
        if i.label.strip() in ("입장", "입장료"):
            i.label = ""
    if len(out.items) > 1 and any(not i.label.strip() for i in out.items):
        # 무엇의 요금인지 모르는 금액은 보여 주지 않는다
        return Fee()
    adult = next((i for i in out.items if i.adult and i.won_max is None), None)
    if adult is None and len(out.items) == 1 and not out.items[0].label.strip() and not out.items[0].won_max:
        # '5,000원' 처럼 대상 없이 금액만 있으면 누구나 내는 요금
        adult = out.items[0]
    items = out.items
    if adult and out.kind == "paid":
        # 어른의 5배가 넘으면 원문 오타로 본다 (예: 어른 21,000원, 청소년 181,000원)
        items = [i for i in items if i is adult or i.won <= adult.won * 5]
    note = ", ".join(_price(i) for i in items[:MAX_ITEMS])
    return Fee(won=adult.won if adult and out.kind == "paid" else None,
               note=f"{note}, {extra}" if extra else note)


def ask(text: str) -> tuple[FeeOutput, dict]:
    import anthropic

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None)
    res = client.messages.parse(
        model=MODEL, max_tokens=4000, output_config={"effort": "low"},
        messages=[{"role": "user", "content": f"{INSTRUCTIONS}\n입장료 원문:\n{text}"}],
        output_format=FeeOutput,
    )
    if res.stop_reason == "refusal" or res.parsed_output is None:
        raise RuntimeError(f"{MODEL} 응답 없음: {res.stop_reason}")
    return res.parsed_output, {"input": res.usage.input_tokens, "output": res.usage.output_tokens}
