"""일정 만들기 사용자당 3회 상한과 비용 기록."""

import pytest
from fastapi.testclient import TestClient

from app.agent import entry
from app.main import app
from app.schemas import tools as t
from app.tools.mock import MockToolbox
from app.tools.plans import PlanBook, PlanLimitError, dollars

REQ = t.TripRequest(region="jeju", start_date="2026-11-03", end_date="2026-11-03", pace="relaxed")


class CountingSelector:
    model = "claude-sonnet-5-5"

    def __init__(self):
        from app.agent.select import rule_select
        self.rule, self.usage = rule_select, {"input": 0, "output": 0}

    def __call__(self, req, days):
        self.usage["input"] += 10_000
        self.usage["output"] += 3_000
        return self.rule(req, days)


def test_cost_is_recorded_per_plan(tmp_path):
    book = PlanBook(tmp_path / "p.json")
    entry.plan_trip(REQ, MockToolbox(), user="u1", selector=CountingSelector(), book=book)
    row = book._rows()[0]
    assert row["user"] == "u1" and row["input"] == 10_000 and row["output"] == 3_000
    assert row["dollars"] == round(dollars("claude-sonnet-5-5", {"input": 10_000, "output": 3_000}), 5) == 0.05


def test_fourth_plan_for_same_user_is_refused(tmp_path):
    book = PlanBook(tmp_path / "p.json", cap=3)
    for _ in range(3):
        entry.plan_trip(REQ, MockToolbox(), user="u1", book=book)
    with pytest.raises(PlanLimitError):
        entry.plan_trip(REQ, MockToolbox(), user="u1", book=book)
    # 다른 사용자, 사용자 id 없는 호출(개발·평가)은 상관없음
    entry.plan_trip(REQ, MockToolbox(), user="u2", book=book)
    entry.plan_trip(REQ, MockToolbox(), book=book)
    assert book.count("u1") == 3 and len(book._rows()) == 5


def test_api_returns_429_when_user_used_up(monkeypatch, tmp_path):
    book = PlanBook(tmp_path / "p.json", cap=0)
    monkeypatch.setattr(entry, "default_plan_book", lambda: book)
    res = TestClient(app).post("/agent/plan-trip", json=REQ.model_dump(mode="json"), headers={"X-User-Id": "u1"})
    assert res.status_code == 429 and "3번" not in res.json()["detail"] and "0번" in res.json()["detail"]


def test_failed_plan_does_not_use_up_a_try(tmp_path, monkeypatch):
    book = PlanBook(tmp_path / "p.json", cap=1)

    class Broken(CountingSelector):
        def __call__(self, req, days):
            self.usage["input"] += 5_000
            raise TimeoutError("Claude 응답 없음")

    with pytest.raises(TimeoutError):
        entry.plan_trip(REQ, MockToolbox(), user="u1", selector=Broken(), book=book)
    # 실패는 비용만 남고 횟수는 그대로라 한 번 더 만들 수 있다
    assert book.count("u1") == 0 and book._rows()[0]["ok"] is False and book._rows()[0]["input"] == 5_000
    entry.plan_trip(REQ, MockToolbox(), user="u1", book=book)
    assert book.count("u1") == 1
