"""카카오 길찾기 하루 호출 예산.

- 무료 한도(미래 운행 정보 길찾기 하루 5,000건)를 개발·평가와 베타가 나눠 쓴다. 평가가 베타 몫을 먹지 않게 한다
- 카카오 리셋 시각을 몰라서 달력 날짜가 아니라 최근 24시간으로 센다
- 사용자 한 명당 하루 상한도 둔다
- 상한에 닿으면 실패가 아니라 False 를 돌려주고, 부르는 쪽이 어림값으로 대신한다

호출한 시각·환경·사용자만 파일에 적는다 (길찾기 응답값은 저장하지 않는다).
"""

import json
import os
import time
from pathlib import Path

DAY_SECONDS = 24 * 60 * 60


class Budget:
    def __init__(self, path: Path, env: str = "dev", total: int = 5000, dev_cap: int = 1000,
                 dev_cap_in_beta: int = 500, beta_started: bool = False, user_cap: int = 150):
        self.path = Path(path)
        self.env = env
        self.total = total
        self.dev_cap = dev_cap_in_beta if beta_started else dev_cap
        self.user_cap = user_cap

    @property
    def is_dev(self) -> bool:
        return self.env != "beta"

    def _load(self, now: float) -> list[list]:
        try:
            rows = json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            rows = []
        return [r for r in rows if now - r[0] < DAY_SECONDS]

    def _save(self, rows: list[list]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows))
        os.replace(tmp, self.path)

    def used(self, now: float | None = None) -> dict:
        rows = self._load(now or time.time())
        dev = sum(r[1] != "beta" for r in rows)
        return {"total": len(rows), "dev": dev, "beta": len(rows) - dev}

    def remaining(self, user: str | None = None, now: float | None = None) -> int:
        """지금 환경(과 사용자)이 앞으로 24시간 안에 더 부를 수 있는 수."""
        now = now or time.time()
        rows = self._load(now)
        left = self.total - len(rows)
        if self.is_dev:
            left = min(left, self.dev_cap - sum(r[1] != "beta" for r in rows))
        elif user:
            left = min(left, self.user_cap - sum(r[1] == "beta" and r[2] == user for r in rows))
        return max(0, left)

    def allows(self, user: str | None = None) -> bool:
        """한 번 더 부를 수 있는지만 본다 (적지 않음)."""
        return self.remaining(user) > 0

    def record(self, user: str | None = None) -> None:
        """카카오에 요청을 실제로 보낸 뒤에 적는다. 보내기 전에 멈추면 안 센다."""
        now = time.time()
        rows = self._load(now)
        rows.append([now, self.env, user])
        self._save(rows)

    def take(self, user: str | None = None) -> bool:
        """바로 부를 때만 쓴다: 부를 수 있으면 적고 True. 상한이면 False."""
        if not self.allows(user):
            return False
        self.record(user)
        return True


def default_budget() -> Budget:
    from app.config import settings

    return Budget(Path(settings.kakao_budget_file), env=settings.app_env, total=settings.kakao_daily_total,
                  dev_cap=settings.kakao_dev_cap, dev_cap_in_beta=settings.kakao_dev_cap_in_beta,
                  beta_started=settings.beta_started, user_cap=settings.kakao_user_cap)
