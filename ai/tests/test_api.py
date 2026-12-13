from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

TRIP = {
    "region": "jeju",
    "start_date": "2026-11-03",
    "end_date": "2026-11-03",
    "days": [{
        "date": "2026-11-03",
        "stops": [
            {"id": "a", "start": "10:00", "end": "11:00",
             "place": {"id": "a", "name": "A", "lat": 33.5, "lng": 126.5,
                       "hours": {"status": "known", "rules": [{"open": "09:00", "close": "18:00"}]}}},
            {"id": "b", "start": "11:10", "end": "12:00",
             "place": {"id": "b", "name": "B", "lat": 33.4, "lng": 126.9,
                       "hours": {"status": "known", "rules": [{"open": "09:00", "close": "18:00"}]}}},
        ],
        "legs": [{"minutes": 60}],
    }],
}


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_validate_trip_returns_violations():
    res = client.post("/tools/validate-trip", json={"trip": TRIP})
    assert res.status_code == 200
    assert [v["type"] for v in res.json()["violations"]] == ["travel_time"]


def test_plan_trip():
    req = {"region": "jeju", "start_date": "2026-11-03", "end_date": "2026-11-04"}
    res = client.post("/agent/plan-trip", json=req)
    assert res.status_code == 200
    assert len(res.json()["trip"]["days"]) == 2


def test_replan_rain():
    # 실외 일정이 없으면 바꿀 게 없다. 빈 답 대신 그대로 가는 안 하나
    req = {"trip": TRIP, "event": {"type": "rain", "at": "2026-11-03T09:00:00",
                                   "location": {"lat": 33.4, "lng": 126.3}}}
    res = client.post("/agent/replan", json=req)
    assert res.status_code == 200
    opts = res.json()["options"]
    assert len(opts) == 1 and opts[0]["label"].startswith("비 오는 시간에 실외 일정 없음, 일정 그대로")


def test_replan_waiting_gives_options():
    req = {"trip": TRIP, "event": {"type": "waiting", "at": "2026-11-03T14:00:00",
                                   "location": {"lat": 33.4, "lng": 126.3}, "minutes": 40}}
    res = client.post("/agent/replan", json=req)
    assert res.status_code == 200 and "options" in res.json()


def test_replan_free_time_is_fill_gap():
    req = {"trip": TRIP, "event": {"type": "free_time", "at": "2026-11-03T14:00:00",
                                   "location": {"lat": 33.4, "lng": 126.3}}}
    assert client.post("/agent/replan", json=req).status_code == 501


def test_understand_rain_event_fits_replan():
    req = {"message": "비 와", "at": "2026-11-03T14:00:00", "location": {"lat": 33.4, "lng": 126.3}}
    res = client.post("/agent/understand", json=req)
    assert res.status_code == 200
    body = res.json()
    assert body["kind"] == "rain" and body["source"] == "rule"
    # 백엔드는 event 를 그대로 /agent/replan 에 넣는다
    replan_req = {"trip": TRIP, "event": body["event"]}
    assert client.post("/agent/replan", json=replan_req).status_code in (200, 501)
