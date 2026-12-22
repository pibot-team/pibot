"""채팅 한 줄을 알아듣기.

새 상황(비, 빈 시간)과, 선택지를 보여 준 뒤의 대답(고르기, 다시 짜기, 그대로 두기), 일정 질문을 나눈다.
LLM 은 나누고 가리키는 것(몇 번째, 어느 장소, 원하는 종류)만 한다. 시각·위치는 요청 그대로,
질문의 답은 장소 데이터로 코드가 만든다. 데이터에 없는 값은 지어내지 않고 '확인 안 됨'이라고 답한다.
키가 없거나 LLM 이 실패하면 단어 규칙으로.
"""

import datetime as dt
import logging
import re
from typing import Literal

from pydantic import BaseModel, Field

from app.agent import ferry
from app.agent.kinds import kind
from app.config import settings
from app.hours.calendar import closure_on, hours_on
from app.parking import nearby_text
from app.schemas import tools as t
from app.schemas.itinerary import Place, Stop

log = logging.getLogger(__name__)

Kind = t.UnderstandKind
Topic = Literal["hours", "parking", "fee", "other"]
HISTORY_TURNS = 6

# "비행기", "비자림", "비싸" 같은 말과 안 헷갈리게 비 뒤에 오는 말까지 본다
RAIN = re.compile(r"비\s*(가|와|오|옴|온|내|쏟|많이|엄청|너무|맞|때문)|빗(방울|줄기|길)|소나기|폭우|장대비|우산|장마")
NOT_RAIN = re.compile(r"비\s*(안|그쳤|그침|멈췄|그치)|비\s*(가\s*)?(안\s*(와|오|옴)|그쳤)")
# 늦음·웨이팅·피곤·문 닫음. 문 닫음은 "몇 시에 닫아?" 같은 질문과 안 헷갈리게 지난 일로 말할 때만
DELAY = re.compile(r"늦(었|어|을\s*것|게\s*(됐|생겼|도착)|어질|어져)|지각|차\s*(가\s*)?막|길\s*(이\s*)?막|막혀|밀렸|늦잠")
WAITING = re.compile(r"웨이팅|대기\s*(가|만|\d)|줄\s*(이|을)?\s*(길|엄청|서|섰)|기다려야|기다리래")
TIRED = re.compile(r"피곤|힘들|지쳤|지친|지쳐|쉬고\s*싶|다리\s*(가\s*)?아|졸려|기운\s*(이\s*)?없|체력")
CLOSED = re.compile(r"문\s*(을\s*)?(닫았|닫혀|잠겨|안\s*열었)|닫았(어|네|더라|대|다)|휴무(래|라|네|더라|였)"
                    r"|쉬는\s*날이(래|네|더라|었)|영업\s*(을\s*)?안\s*(해|하네|한대|하더라)|폐업|임시\s*휴업")
MINUTES = re.compile(r"(\d+)\s*분")
HOUR = re.compile(r"(한|1|두|2)\s*시간(\s*반)?")
EVENT_KINDS = (("closed", CLOSED), ("waiting", WAITING), ("delay", DELAY), ("tired", TIRED))


def _minutes(text: str) -> int | None:
    if m := MINUTES.search(text):
        extra = int(m.group(1))
        h = HOUR.search(text[: m.start()])
        return (60 * (1 if h.group(1) in "한1" else 2) if h else 0) + extra
    if h := HOUR.search(text):
        return 60 * (1 if h.group(1) in "한1" else 2) + (30 if h.group(2) else 0)
    return None


FREE_TIME = re.compile(
    r"시간\s*(이\s*)?(좀\s*|많이\s*)?(남|비|떠|여유)|할\s*(게|거)\s*없|(뭐|머)\s*하지|심심|일찍\s*(끝|나왔|나옴)"
    r"|어디\s*(더\s*)?(갈까|가지)|더\s*갈\s*(데|곳)"
)
KEEP = re.compile(r"원래\s*(대로|거|일정)|그대로\s*(갈|할|두|가)|안\s*바꿀|바꾸지\s*(마|말)|취소|안\s*할래|그냥\s*갈래")
YES = re.compile(r"그걸로|그거로|그거\s*(할|좋|로)|오케이|ㅇㅋ|그렇게\s*(해|하자|할)")
# "좋아", "콜" 은 짧게 답할 때만 승낙. "오늘 날씨 좋다" 는 아니다
SHORT_YES = re.compile(r"^\s*(응|어|네|넹|웅)?\s*(좋아|좋다|좋네|좋아요|콜)\s*[.!~ㅎ]*\s*$")
ORDINALS = [
    (re.compile(r"(첫|1)\s*(번째|번|째)|첫\s*(거|번)"), 0),
    (re.compile(r"(두|둘|2)\s*(번째|번|째)|둘째"), 1),
    (re.compile(r"(세|셋|3)\s*(번째|번|째)|셋째"), 2),
]
LAST = re.compile(r"마지막|맨\s*(아래|뒤)")
NEGATE = re.compile(r"말고|빼고|대신|싫|별로")
REVISE = re.compile(r"말고|빼고|대신|싫|별로|다른\s*(데|곳|거)|멀어|멀다|가까운|가깝|근처로|덜\s*먼")
CLOSER = re.compile(r"멀어|멀다|가까운|가깝|근처로|덜\s*먼")
THAT = re.compile(r"그거|그곳|거기|이거|저거")
KIND_WORDS = {
    "카페": re.compile(r"카페|커피|디저트|빵"),
    "문화시설": re.compile(r"박물관|미술관|전시|갤러리|뮤지엄"),
    "레포츠": re.compile(r"체험|액티비티|레포츠"),
    "쇼핑": re.compile(r"쇼핑|기념품|시장"),
    "관광지": re.compile(r"관광지|명소"),
}
TOPICS: list[tuple[Topic, re.Pattern]] = [
    ("parking", re.compile(r"주차")),
    ("fee", re.compile(r"입장료|요금|얼마|무료|돈\s*내")),
    ("hours", re.compile(r"몇\s*시|영업|열어|여나|열려|문\s*(닫|열)|쉬어|쉬나|쉬는|휴무|오늘\s*해|하는\s*날")),
]

INSTRUCTIONS = """제주 렌터카 여행 중인 사용자가 여행 도우미 Pibot 채팅에 보낸 말을 나눈다.

- rain: 지금 비가 오거나 곧 온다고 말함 ("비 와", "빗방울 떨어진다")
- free_time: 다음 일정까지 시간이 남아서 갈 곳을 찾음 ("시간 남는데 뭐 하지", "일찍 끝났어")
- choose: 보여 준 선택지 중 하나를 고름 ("첫 번째로", "미술관 좋다", "그걸로"). option_index 는 목록의 번호 그대로 (첫 번째면 1)
- revise: 보여 준 선택지나 일정이 마음에 안 들어 조건을 바꿔 다시 짜 달라고 함 ("미술관 말고 카페 같은 데", "너무 멀어")
  avoid_place_ids 에 빼 달라고 한 장소 id, want_kinds 에 원하는 종류, closer 는 더 가까운 곳을 원할 때
- keep: 바꾸지 않고 원래 일정대로 가겠다고 함 ("그냥 원래대로 갈래")
- question: 장소에 대해 물어봄. place_id 는 어느 장소인지 ("거기"면 지금 있거나 다음 일정),
  topic 은 hours(영업시간·휴무), parking(주차), fee(입장료), other(그 밖)
- delay: 일정보다 늦어짐 ("30분 늦을 것 같아", "차 막혀"). minutes 는 말한 만큼 (없으면 비움)
- waiting: 지금 가려는 곳에 줄·웨이팅이 있음 ("웨이팅 40분이래"). minutes, place_id 는 어느 곳인지
- tired: 피곤하거나 쉬고 싶음 ("다리 아파", "좀 쉬고 싶어")
- closed: 가 보니 문을 닫았음 ("문 닫았어", "오늘 휴무래"). place_id 는 어느 곳인지. 영업시간을 묻는 건 question
- none: 그 밖의 모든 말. 비가 그쳤다, 잡담도 none

선택지를 보여 주지 않았으면 choose·keep 은 쓰지 않는다. 장소 id 는 아래 목록에 있는 것만 쓴다. 애매하면 none."""


class _Read(BaseModel):
    kind: Kind
    option_index: int | None = None
    avoid_place_ids: list[str] = Field(default_factory=list)
    want_kinds: list[t.WantKind] = Field(default_factory=list)
    closer: bool = False
    place_id: str | None = None
    topic: Topic | None = None
    minutes: int | None = None


# ---------------------------------------------------------------- 장소 찾기

def _norm(name: str) -> str:
    return re.sub(r"\(.*?\)|\s", "", name)


def _option_places(req: t.UnderstandIn) -> list[list[Place]]:
    """선택지마다 새로 들어간 장소. 원래 일정에 있던 곳(시각만 옮긴 곳)과
    모든 선택지에 똑같이 있는 것(일찍 끝낸 곳 등)은 뺀다."""
    before = {s.place.id for d in req.trip.days for s in d.stops} if req.trip else set()
    out = []
    for o in req.shown_options:
        changed = set(o.changed_stop_ids)
        out.append([s.place for d in o.trip.days for s in d.stops if s.id in changed and s.place.id not in before])
    common = set.intersection(*({p.id for p in ps} for ps in out)) if len(out) > 1 else set()
    return [[p for p in ps if p.id not in common] for ps in out]


def _today(req: t.UnderstandIn) -> list[Stop]:
    if req.trip is None:
        return []
    return next((d.stops for d in req.trip.days if d.date == req.at.date()), [])


def _known(req: t.UnderstandIn) -> dict[str, Place]:
    places = {}
    if req.trip:
        places |= {s.place.id: s.place for d in req.trip.days for s in d.stops}
    for ps in _option_places(req):
        places |= {p.id: p for p in ps}
    return places


# 이름 한 단어만으로는 어느 곳인지 모르는 말
GENERIC = {"제주", "샘플", "카페", "식당", "실내", "해변", "공원", "본점", "제주점"}
SUFFIX = re.compile(r"(해수욕장|해변|공원|오름|폭포|박물관|미술관|해안도로|제주)$")


def _aliases(name: str) -> set[str]:
    """사람들이 부르는 이름. '협재해수욕장' -> 협재, '아르떼뮤지엄 제주' -> 아르떼뮤지엄."""
    full = _norm(name)
    words = re.sub(r"\(.*?\)", " ", name).split()
    out = {full, SUFFIX.sub("", full)} | {w for w in words if w not in GENERIC}
    return {a for a in out if len(a) >= 2 and a not in GENERIC}


def _named(text: str, places) -> list[Place]:
    """말에 이름이 나온 장소. 더 길게 맞은 것 먼저 ('한림공원'이 '한림'보다 앞)."""
    text = _norm(text)
    hits = {}
    for p in places:
        if m := max((len(a) for a in _aliases(p.name) if a in text), default=0):
            hits[p.id] = (m, p)
    return [p for _, p in sorted(hits.values(), key=lambda x: -x[0])]


def _here(req: t.UnderstandIn) -> Place | None:
    """'거기'. 지금 있는 일정, 없으면 다음 일정."""
    now = req.at.time()
    stops = _today(req)
    stop = next((s for s in stops if s.start <= now <= s.end), None) or next((s for s in stops if s.start > now), None)
    return stop.place if stop else None


# ---------------------------------------------------------------- 규칙

def _event_kind(message: str) -> Kind | None:
    """늦음·웨이팅·피곤·문 닫음. "웨이팅 있어?", "길 막혀?" 처럼 묻는 말은 아니다."""
    if RAIN.search(message):
        return None
    for kind_, pat in EVENT_KINDS:
        if pat.search(message) and not (kind_ in ("waiting", "delay") and message.rstrip().endswith("?")):
            return kind_
    return None


def rule_kind(message: str) -> Kind:
    """선택지·일정 없이 새 상황만 볼 때."""
    if NOT_RAIN.search(message):
        return "free_time" if FREE_TIME.search(message) else "none"
    if RAIN.search(message):
        return "rain"
    if event := _event_kind(message):
        return event
    if FREE_TIME.search(message):
        return "free_time"
    return "none"


def _kinds_in(text: str) -> list[str]:
    return [k for k, pat in KIND_WORDS.items() if pat.search(text)]


def _rule_revise(req: t.UnderstandIn) -> _Read:
    msg = req.message
    every = [p for ps in _option_places(req) for p in ps]
    m = NEGATE.search(msg)
    before, after = (msg[: m.start()], msg[m.end():]) if m else ("", msg)
    avoid = _named(before, list(_known(req).values()))
    # "미술관 말고" -> 보여 준 곳 중 그 종류
    gone = _kinds_in(before)
    avoid += [p for p in every if kind(p) in gone]
    if not avoid and every:
        # "그거 말고", "다른 데", "너무 멀어" -> 보여 준 곳 다
        avoid = every
    return _Read(kind="revise", avoid_place_ids=list(dict.fromkeys(p.id for p in avoid)),
                 want_kinds=[k for k in _kinds_in(after) if k not in gone],
                 closer=bool(CLOSER.search(msg)))


def _rule_choose(req: t.UnderstandIn) -> int | None:
    n = len(req.shown_options)
    for pat, i in ORDINALS:
        if pat.search(req.message) and i < n:
            return i
    if LAST.search(req.message):
        return n - 1
    per_option = _option_places(req)
    named = {p.id for p in _named(req.message, [p for ps in per_option for p in ps])}
    hits = [i for i, ps in enumerate(per_option) if named & {p.id for p in ps}]
    if len(hits) == 1:
        return hits[0]
    if n == 1 and (YES.search(req.message) or SHORT_YES.match(req.message)):
        return 0
    return None


def rule_read(req: t.UnderstandIn) -> _Read:
    msg = req.message
    if req.shown_options:
        if KEEP.search(msg):
            return _Read(kind="keep")
        if REVISE.search(msg):
            return _rule_revise(req)
        if (i := _rule_choose(req)) is not None:
            return _Read(kind="choose", option_index=i)
    elif NEGATE.search(msg) and _named(msg, [s.place for s in _today(req)]):
        # 선택지 없이 "협재 말고 다른 데"
        return _rule_revise(req)
    if (event := _event_kind(msg)) and not NOT_RAIN.search(msg):
        place = None
        if event in ("waiting", "closed"):
            named = _named(msg, list(_known(req).values()))
            place = named[0] if named else _here(req)
        return _Read(kind=event, minutes=_minutes(msg), place_id=place.id if place else None)
    for topic, pat in TOPICS:
        if pat.search(msg):
            named = _named(msg, list(_known(req).values()))
            place = named[0] if named else _here(req)
            return _Read(kind="question", topic=topic, place_id=place.id if place else None)
    return _Read(kind=rule_kind(msg))


# ---------------------------------------------------------------- LLM

def prompt(req: t.UnderstandIn) -> str:
    lines = [f"지금 {req.at:%m/%d %H:%M}"]
    if req.history:
        lines.append("앞선 대화:")
        lines += [f"{'사용자' if h.role == 'user' else 'Pibot'}: {h.text}" for h in req.history[-HISTORY_TURNS:]]
    if req.shown_options:
        lines.append("보여 준 선택지 (번호 | 문구 | 새로 들어간 장소 id 이름 분류):")
        for i, (o, ps) in enumerate(zip(req.shown_options, _option_places(req), strict=True), start=1):
            lines.append(f"{i} | {o.label} | " + ", ".join(f"{p.id} {p.name} {kind(p)}" for p in ps))
    else:
        lines.append("보여 준 선택지: 없음")
    if today := _today(req):
        lines.append("오늘 일정 (장소 id | 시각 | 이름):")
        lines += [f"{s.place.id} | {s.start:%H:%M}-{s.end:%H:%M} | {s.place.name}" for s in today]
    lines += ["", f"사용자: {req.message}"]
    return "\n".join(lines)


# 형식이 틀린 답일 때 묻는 횟수 (처음 포함)
FORMAT_TRIES = 2


class LLMUnderstander:
    def __init__(self, model: str = "claude-haiku-5-5", client=None):
        self.model = model
        self.client = client

    def _client(self):
        if self.client is None:
            import anthropic

            # 채팅 답이 늦으면 안 되니 짧게. 넘기면 규칙으로
            self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None,
                                              timeout=15, max_retries=1)
        return self.client

    def __call__(self, req: t.UnderstandIn) -> _Read:
        # 답 형식이 틀리면(잘리거나 목록에 없는 값) 한 번만 다시 묻는다. 시간 초과는 다시 안 묻고 규칙으로
        for attempt in range(FORMAT_TRIES):
            try:
                return self._once(req)
            except ValueError:  # pydantic ValidationError 도 여기
                if attempt == FORMAT_TRIES - 1:
                    raise
                log.info("채팅 이해 형식 틀림, 한 번 더")
        raise AssertionError

    def _once(self, req: t.UnderstandIn) -> _Read:
        # 생각(adaptive thinking)도 max_tokens 에서 나가서 300 이면 답이 잘릴 때가 있었다
        res = self._client().messages.parse(
            model=self.model, max_tokens=1000, system=INSTRUCTIONS,
            messages=[{"role": "user", "content": prompt(req)}],
            output_format=_Read,
        )
        if res.parsed_output is None:
            raise ValueError("분류 결과 없음")
        read = res.parsed_output
        # 사람 말("첫 번째")과 맞추려고 목록은 1번부터 보여 준다. 코드에선 0부터
        if read.option_index is not None:
            read = read.model_copy(update={"option_index": read.option_index - 1})
        return _checked(read, req)


def _checked(read: _Read, req: t.UnderstandIn) -> _Read:
    """LLM 이 가리킨 것이 실제로 있는지. 말이 안 되면 실패로 보고 규칙으로 넘긴다."""
    n = len(req.shown_options)
    if read.kind == "keep" and not n:
        raise ValueError("선택지 없이 그대로 두기")
    if read.kind == "choose" and not (read.option_index is not None and 0 <= read.option_index < n):
        raise ValueError("없는 선택지")
    known = _known(req)
    read.avoid_place_ids = [i for i in read.avoid_place_ids if i in known]
    if read.place_id not in known:
        read.place_id = None
    if read.kind in ("question", "waiting", "closed"):
        read.topic = read.topic or ("other" if read.kind == "question" else None)
        if read.place_id is None and (here := _here(req)):
            read.place_id = here.id
    if read.minutes is not None and not 0 < read.minutes <= 300:
        read.minutes = None
    return read


def default_understander():
    return LLMUnderstander() if settings.anthropic_api_key else None


# ---------------------------------------------------------------- 답

def answer(place: Place | None, topic: Topic, date: dt.date) -> str:
    if place is None:
        return "어느 곳을 말하는지 모르겠어요. 장소 이름으로 다시 물어봐 주세요."
    name = place.name
    if topic == "hours":
        closed = closure_on(place.closed_weekdays, place.other_closures, date)
        if closed and closed.certain:
            return f"{name} 오늘은 쉬는 날이에요 ({closed.reason})."
        if closed:
            return f"{name} 오늘 쉴 수도 있어요 ({closed.reason}). 가기 전에 확인해 주세요."
        hours = hours_on(place.hours, date)
        if hours is None:
            return f"{name} 영업시간은 확인이 안 돼요. 가기 전에 한 번 확인해 주세요."
        if hours is False:
            return f"{name} 오늘은 문을 안 열어요."
        if hours.open == dt.time(0) and hours.close >= dt.time(23, 59):
            return f"{name}은(는) 늘 열려 있어요."
        text = f"{name} 오늘 {hours.open:%H:%M}~{hours.close:%H:%M} 열어요."
        if hours.breaks:
            text += " " + ", ".join(f"{b.start:%H:%M}~{b.end:%H:%M}" for b in hours.breaks) + "은 브레이크타임이에요."
        if hours.last_entry:
            text += f" 입장은 {hours.last_entry:%H:%M}까지예요."
        return text
    if topic == "parking":
        near = None if place.parking else nearby_text(place.lat, place.lng)
        if place.parking is None:
            return f"{name} 주차 정보는 확인이 안 돼요." + (f" {near}이 있어요." if near else "")
        if place.parking:
            return f"{name} 주차장 있어요." + (f" ({place.parking_note})" if place.parking_note else "")
        return f"{name} 주차장은 없어요. " + (f"{near}이 있어요." if near else "근처 주차장을 찾아봐야 해요.")
    if topic == "fee":
        check = "바뀌었을 수 있으니 가기 전에 확인해 주세요."
        if place.fee == 0:
            return f"{name} 입장료는 무료예요." + (f" ({place.fee_note})" if place.fee_note else "")
        if place.fee is None:
            # 입장료는 모르고 체험·이용 요금만 아는 곳
            return (f"{name} 이용 요금은 {place.fee_note}이에요. {check}" if place.fee_note
                    else f"{name} 입장료는 확인이 안 돼요.")
        return f"{name} 입장료는 {place.fee_note or f'{place.fee:,}원'}이에요. {check}"
    return "그건 아직 제가 확인할 수 없어요. 영업시간, 주차, 입장료는 물어보시면 알려 드릴게요."


# ---------------------------------------------------------------- 진입

def understand(req: t.UnderstandIn, llm=None) -> t.UnderstandOut:
    if island := ferry.asked_island(req.message):
        # 배편 섬은 일정에 안 넣는다. LLM 부르기 전에 답하고 요청 수만 센다
        ferry.record(island)
        return t.UnderstandOut(kind="question", answer=ferry.answer(island), source="rule")
    read, source = None, "rule"
    if llm is not None:
        try:
            read, source = llm(req), "llm"
        except Exception as e:  # noqa: BLE001  LLM 이 안 되면 규칙으로
            log.warning("채팅 이해 실패, 규칙으로: %s", type(e).__name__)
    if read is None:
        read = rule_read(req)

    out = t.UnderstandOut(kind=read.kind, source=source)
    if read.kind in ("rain", "delay", "waiting", "tired", "closed", "free_time", "revise"):
        # revise 는 rain 으로 다시 짠다 (빼 달라는 곳·원하는 종류는 wish 로, 비가 없어도 그 곳만 바꾼다)
        event_type = "rain" if read.kind == "revise" else read.kind
        place_id = read.place_id if read.kind in ("waiting", "closed") else None
        out.event = t.TripEvent(type=event_type, at=req.at, location=req.location, message=req.message,
                                minutes=read.minutes if read.kind in ("delay", "waiting") else None,
                                place_id=place_id)
    if read.kind == "choose":
        out.option_index = read.option_index
    if read.kind == "revise":
        out.wish = t.ReplanWish(text=req.message, avoid_place_ids=read.avoid_place_ids,
                                want_kinds=read.want_kinds, closer=read.closer)
    if read.kind == "question":
        place = _known(req).get(read.place_id) if read.place_id else None
        out.place_id = place.id if place else None
        out.answer = answer(place, read.topic or "other", req.at.date())
    return out
