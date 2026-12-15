import datetime as dt

from app.agent.understand import answer
from app.fees import Fee, FeeItem, FeeOutput, rule_parse, to_fee
from app.schemas.itinerary import Place
from app.tools.tourapi import place_row

DAY = dt.date(2026, 11, 3)


def out(kind, *items, extra=None):
    """items: (label, won) 또는 (label, won, won_max). 첫 항목을 어른 요금으로 본다."""
    return FeeOutput(kind=kind, extra=extra, items=[
        FeeItem(label=i[0], won=i[1], won_max=i[2] if len(i) > 2 else None, adult=n == 0)
        for n, i in enumerate(items)])


def test_plain_free_skips_llm():
    assert rule_parse(" 무료 ") == Fee(won=0)
    assert rule_parse("무료※ 체험료 별도") is None


def test_paid_keeps_source_amounts():
    text = "[개인]- 일반 3,000원- 청소년·어린이 1,500원[단체]- 일반 2,500원"
    assert to_fee(out("paid", ("일반", 3000), ("청소년, 어린이", 1500)), text) == Fee(
        won=3000, note="일반 3,000원, 청소년·어린이 1,500원")


def test_amount_not_in_source_is_unknown():
    assert to_fee(out("paid", ("성인", 5000)), "성인 6,000원") == Fee()
    assert to_fee(out("free"), "자세한 사항은 전화문의") == Fee()


def test_source_typo_is_dropped_but_kids_pass_is_kept():
    typo = "일반 21,000원, 청소년 181,000원, 어린이 15,000원"
    fee = to_fee(out("paid", ("일반", 21000), ("청소년", 181000), ("어린이", 15000)), typo)
    assert fee.note == "일반 21,000원, 어린이 15,000원"
    kids = to_fee(out("paid", ("성인", 12000), ("어린이 2시간", 25000)), "성인 12,000원 어린이 2시간 25,000원")
    assert kids.note == "성인 12,000원, 어린이 2시간 25,000원"


def test_program_price_is_not_admission():
    fee = to_fee(out("program", ("감귤따기", 16000)), "감귤따기 16,000원")
    assert fee == Fee(won=None, note="감귤따기 16,000원")
    # 무엇의 요금인지 모르면 보여 주지 않는다
    assert to_fee(out("program", ("", 7000), ("", 2000)), "감귤체험 7,000원 먹이체험 2,000원") == Fee()


def test_single_amount_range_and_extra():
    assert to_fee(out("paid", ("입장료", 6000)), "6,000원") == Fee(won=6000, note="6,000원")
    assert to_fee(out("paid", ("", 1000, 2000)), "1,000원~2,000원") == Fee(won=None, note="1,000~2,000원")
    assert to_fee(out("free", extra="체험료 별도"), "무료 (체험료 별도)") == Fee(won=0, note="체험료 별도")


def test_answers():
    def ask(**kw):
        return answer(Place(id="a", name="비자림", lat=33.4, lng=126.8, **kw), "fee", DAY)

    check = "바뀌었을 수 있으니 가기 전에 확인해 주세요."
    assert ask(fee=3000, fee_note="일반 3,000원, 어린이 1,500원") == (
        f"비자림 입장료는 일반 3,000원, 어린이 1,500원이에요. {check}")
    assert ask(fee=0) == "비자림 입장료는 무료예요."
    assert ask(fee=0, fee_note="체험료 별도") == "비자림 입장료는 무료예요. (체험료 별도)"
    assert ask(fee_note="감귤따기 16,000원") == f"비자림 이용 요금은 감귤따기 16,000원이에요. {check}"
    assert ask() == "비자림 입장료는 확인이 안 돼요."


def test_place_row_takes_fee_from_info_only_when_intro_has_none():
    item = {"contentid": "1", "contenttypeid": "12", "title": "비자림", "mapx": "126.8", "mapy": "33.4"}
    assert place_row(item, None, None, {"입장료": "일반 3,000원"})["fee_text"] == "일반 3,000원"
    assert place_row(item, None, None)["fee_text"] is None
    museum = item | {"contenttypeid": "14"}
    assert place_row(museum, None, {"usefee": "무료"}, {"입장료": "1,000원"})["fee_text"] == "무료"
