"""일정 만들기 사용자당 상한과 비용 기록 (베타, 12/13 결정: Sonnet 유지, 사용자당 3회).

장부는 JSON 파일 하나: 만든 시각, 사용자, 모델, 입력·출력 토큰, 달러. 사용자 id 는 백엔드가 덮어쓴 값.
상한은 베타 기간 전체로, 성공한 것만 센다 (하루가 아님). 서버 오류·시간 초과로 실패하면 비용만 남기고 횟수는 안 깎는다. 사용자 id 가 없으면(개발·평가) 상한 없이 비용만 기록.
"""

import json
import os
import time
from pathlib import Path

from app.config import settings

# 100만 토큰당 달러 (입력, 출력)
PRICE = {"claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50)}


class PlanLimitError(Exception):
    """사용자당 일정 만들기 횟수를 다 썼다."""


def dollars(model: str | None, usage: dict) -> float:
    if not model or model not in PRICE:
        return 0.0
    price_in, price_out = PRICE[model]
    return (usage.get("input", 0) * price_in + usage.get("output", 0) * price_out) / 1_000_000


class PlanBook:
    def __init__(self, path: str | Path, cap: int = 3):
        self.path, self.cap = Path(path), cap

    def _rows(self) -> list[dict]:
        return json.loads(self.path.read_text()) if self.path.exists() else []

    def count(self, user: str) -> int:
        # 성공한 일정 만들기만 센다 (실패는 비용만 남고 횟수는 안 깎음)
        return sum(r["user"] == user and r.get("ok", True) for r in self._rows())

    def check(self, user: str | None) -> None:
        if user and self.count(user) >= self.cap:
            raise PlanLimitError(f"일정 만들기는 한 사람당 {self.cap}번까지예요")

    def record(self, user: str | None, model: str | None, usage: dict, ok: bool = True) -> dict:
        row = {"ts": round(time.time()), "env": settings.app_env, "user": user, "model": model, "ok": ok,
               "input": usage.get("input", 0), "output": usage.get("output", 0),
               "dollars": round(dollars(model, usage), 5)}
        rows = self._rows() + [row]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows))
        os.replace(tmp, self.path)
        return row

    def total(self) -> float:
        return round(sum(r["dollars"] for r in self._rows()), 4)


def default_plan_book() -> PlanBook:
    return PlanBook(settings.plan_book_file, settings.plan_user_cap)
