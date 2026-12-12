"""실제 DB·카카오·기상청으로 처음부터 끝까지 돌려 보기.

일정 짜기 → 검사 → 비 재계획 → 채팅 이해 → 검색 → 빈 시간.
단위 테스트(샘플·가짜 도구)가 못 잡는 문제를 찾는 용도. 키와 DB 는 .env 에서 읽는다.
Anthropic 키가 없거나 실패하면 LLM 부분은 규칙으로 돌아간다 (로그에 남음).

    cd ai && PYTHONPATH=. python scripts/e2e_check.py
"""
import datetime as dt
import logging
import time

import psycopg

from app.agent import entry
from app.agent.kinds import is_cafe, is_meal, on_chuja
from app.agent.window import day_window
from app.config import settings
from app.places import all_places
from app.schemas import tools as t

logging.basicConfig(level=logging.WARNING, format="  log %(name)s: %(message)s")
D0 = dt.date(2026, 12, 17)
problems = []
def bad(msg): problems.append(msg); print("  !!", msg)
def after_dinner(label, day):
    """저녁 뒤에 일정이 있거나 저녁이 17:30 전이면 문제 (재계획 선택지도)."""
    meals = [i for i, s in enumerate(day.stops) if s.meal == "dinner"]
    if meals and meals[0] != len(day.stops) - 1: bad(f"[{label}] 저녁 뒤에 일정 있음")
    if meals and day.stops[meals[0]].start < dt.time(17, 30): bad(f"[{label}] 저녁이 {day.stops[meals[0]].start:%H:%M}")

print("== 1. DB 장소")
ps = all_places()
print(f"  장소 {len(ps)}곳, source={ {p.source for p in ps} }")
print(f"  영업시간 있음 {sum(p.hours is not None for p in ps)}, 실내/실외 판정 {sum(p.indoor!='unknown' for p in ps)}, 사진 {sum(bool(p.image_url) for p in ps)}, 주차 정보 {sum(p.parking is not None for p in ps)}")
if len(ps) < 4000: bad("DB 대신 샘플을 읽고 있음")

print("\n== 2. 일정 짜기 (2박 3일, 렌터카, 첫날 오전 도착·마지막 날 오후 출발)")
req = t.TripRequest(region="제주", start_date=D0, end_date=D0 + dt.timedelta(days=2), travelers=2,
                    budget=300000, preferences=["바다", "카페"], start_point=t.LatLng(lat=33.5066, lng=126.4930),
                    arrive_part="morning", depart_part="afternoon")
t0 = time.time(); out = entry.plan_trip(req); print(f"  {time.time()-t0:.1f}초")
trip = out.trip
conn = psycopg.connect(settings.database_url)
seen_ids = set()
for day in trip.days:
    win = day_window(req, day.date)
    print(f"  -- {day.date} ({'월화수목금토일'[day.date.weekday()]}) 일정 시간 {day.start_at:%H:%M}~{day.end_at:%H:%M}")
    cafes = 0; lunch = False; dinner = False
    for i, s in enumerate(day.stops):
        p = s.place
        row = conn.execute("select name, lat, hours_text, rest_text from places where id=%s", (p.id,)).fetchone() if p.source == "tourapi" else None
        leg = day.legs[i - 1].minutes if i else None
        tag = "카페" if is_cafe(p) else ("식사" if is_meal(p) else p.category)
        print(f"   {s.start:%H:%M}-{s.end:%H:%M} {p.name} [{tag}/{p.indoor}] 이동{leg}분 | 원문시간: {(row[2] or '-')[:60] if row else '(DB 아님)'} | 휴무: {(row[3] or '-')[:30] if row else ''}")
        if p.source == "tourapi" and not row: bad(f"{p.name} id가 DB에 없음")
        if row and row[0] != p.name: bad(f"{p.id} 이름 다름 {row[0]} vs {p.name}")
        if on_chuja(p): bad(f"추자도 장소 {p.name}")
        if is_cafe(p): cafes += 1
        if is_meal(p) and dt.time(11) <= s.start <= dt.time(14): lunch = True
        if is_meal(p) and dt.time(17) <= s.start <= dt.time(20, 30): dinner = True
        if s.meal and not is_meal(p): bad(f"{p.name} 식당 아닌데 meal={s.meal}")
        if p.id in seen_ids: bad(f"{p.name} 두 번 들어감")
        seen_ids.add(p.id)
        if s.start < day.start_at or s.end > day.end_at: bad(f"{p.name} 일정 시간 밖 ({s.start:%H:%M}-{s.end:%H:%M})")
        if s.end <= s.start: bad(f"{p.name} 끝이 시작보다 빠름")
        if i:
            prev = day.stops[i - 1]
            gap = (dt.datetime.combine(day.date, s.start) - dt.datetime.combine(day.date, prev.end)).seconds // 60
            if gap < leg: bad(f"{prev.place.name}→{p.name} 이동 {leg}분인데 간격 {gap}분")
            if gap - leg > 90: bad(f"{prev.place.name}→{p.name} 빈 시간 {gap-leg}분")
    if cafes > 1: bad(f"{day.date} 카페 {cafes}곳")
    if win.lunch and not lunch: bad(f"{day.date} 점심 없음")
    if win.dinner and not dinner: bad(f"{day.date} 저녁 없음")
    if day.stops and win.dinner and day.stops[-1].end < dt.time(18): bad(f"{day.date} {day.stops[-1].end:%H:%M}에 끝남")
    if len(day.legs) != max(len(day.stops) - 1, 0): bad(f"{day.date} legs 개수 안 맞음")
print("  짜기 결과 위반:", [(v.type, v.severity, v.message) for v in out.violations] or "없음")
v2 = entry.validate_trip(t.ValidateTripIn(trip=trip)).violations
print("  validate-trip 다시 검사:", [(v.type, v.severity, v.message) for v in v2] or "없음")
errs = [v for v in v2 if v.severity == "error"]
if errs: bad(f"error 위반 {len(errs)}개")

print("\n== 3. 비 재계획 (1일차 13:30)")
d1 = trip.days[0]
here = d1.stops[min(1, len(d1.stops) - 1)].place
ev = t.TripEvent(type="rain", at=dt.datetime.combine(D0, dt.time(13, 30)), location=t.LatLng(lat=here.lat, lng=here.lng))
t0 = time.time(); rp = entry.replan(t.ReplanIn(trip=trip, event=ev)); print(f"  {time.time()-t0:.1f}초, 선택지 {len(rp.options)}개")
for o in rp.options:
    day = o.trip.days[0]
    print(f"   [{o.label}] 바뀜 {len(o.changed_stop_ids)} | " + " → ".join(f"{s.start:%H:%M} {s.place.name}" for s in day.stops))
    ve = [v for v in entry.validate_trip(t.ValidateTripIn(trip=o.trip)).violations if v.severity == "error" and v.type != "rain_outdoor"]
    if ve: bad(f"재계획 [{o.label}] error: {[v.message for v in ve]}")
    after_dinner(o.label, day)

print("\n== 4. 채팅 이해")
hist = []
for msg in ["비 와", "박물관 말고 카페 같은 데", "첫 번째로 할게", "거기 주차돼?", "몇 시까지 해?", "오늘 날씨 좋다"]:
    u = entry.understand(t.UnderstandIn(message=msg, at=ev.at, location=ev.location, history=hist,
                                        shown_options=rp.options, trip=trip))
    print(f"   '{msg}' → {u.kind} opt={u.option_index} wish={u.wish.want_kinds if u.wish else None} place={u.place_id} ans={u.answer} ({u.source})")

print("\n== 5. 검색 (벡터)")
for q in ["비 올 때 아이랑 갈 실내", "노을 보이는 바다 카페"]:
    t0 = time.time(); r = entry.search_places(t.SearchPlacesIn(query=q, near=t.LatLng(lat=33.25, lng=126.4), radius_km=20, limit=5))
    print(f"   '{q}' {time.time()-t0:.1f}초:", [h.place.name for h in r.hits])

print("\n== 6. 빈 시간 (15:00~17:00)")
g = entry.fill_gap(t.FillGapIn(location=ev.location, now=dt.datetime.combine(D0, dt.time(15)), until=dt.datetime.combine(D0, dt.time(17))))
print("  ", [s.place.name for s in g.suggestions])

print("\n== 7. 늦음·웨이팅·피곤·문 닫음 (2일차)")
d2 = trip.days[1]
st = d2.stops
mid = st[len(st) // 2]
cases = [
    ("delay", dt.datetime.combine(d2.date, mid.start), mid.place, 30, None),
    ("waiting", dt.datetime.combine(d2.date, mid.start), mid.place, 40, mid.place.id),
    ("tired", dt.datetime.combine(d2.date, st[1].end), st[1].place, None, None),
    ("closed", dt.datetime.combine(d2.date, mid.start), mid.place, None, mid.place.id),
]
for typ, when, where, minutes, pid in cases:
    ev = t.TripEvent(type=typ, at=when, location=t.LatLng(lat=where.lat, lng=where.lng), minutes=minutes, place_id=pid)
    t0 = time.time()
    rp = entry.replan(t.ReplanIn(trip=trip, event=ev))
    print(f"  [{typ} {when:%H:%M} {where.name}] {time.time()-t0:.1f}초, 선택지 {len(rp.options)}개")
    if not rp.options:
        bad(f"{typ}: 선택지 없음")
    for o in rp.options:
        day = o.trip.days[1]
        print(f"   - {o.label} | " + " → ".join(f"{s.start:%H:%M} {s.place.name}" for s in day.stops))
        errs = [v.message for v in o.violations if v.severity == "error"]
        if errs:
            bad(f"{typ} [{o.label}] 오류: {errs}")
        after_dinner(f"{typ} {o.label}", day)
        past = [s for s in d2.stops if dt.datetime.combine(d2.date, s.end) <= when]
        if any(s not in day.stops for s in past):
            bad(f"{typ} [{o.label}] 지난 일정이 바뀜")

print("\n== 결과:", "문제 없음" if not problems else f"문제 {len(problems)}개")
for p in problems: print("  -", p)
