"""배를 타야 가는 섬(우도·가파도·마라도·비양도·추자도·차귀도) 요청.

렌터카 일정 자동 후보에서는 빠져 있다. 사용자가 직접 가고 싶다고 하면 배편 여행은 지원하지 않는다고 답하고,
몇 번 그런 요청이 왔는지만 센다 (말 내용·사용자는 남기지 않음). 수요가 보이면 배편 지원을 다시 본다.
"""

import json
import os
import re
import time
from pathlib import Path

from app.agent.kinds import ISLANDS

# '우도 가고 싶어', '우도에 들어갈래', '가파도 일정 넣어줘'. '비양도 보이는 카페'처럼 섬을 보기만 하는 말은 아니다
WANT = re.compile(rf"({'|'.join(ISLANDS)})\s*(?:에|로|까지|도|는|은)?\s*(?:가|갈|들어|넣|배|여행|투어|일정|건너)")
ANSWER = ("{island}처럼 배를 타고 가는 섬은 아직 일정에 넣어 드리지 못해요. "
          "피봇은 렌터카로 다니는 본섬 일정만 짜요. 배 시간은 선사에서 확인해 주세요.")


def asked_island(message: str) -> str | None:
    m = WANT.search(message)
    return m.group(1) if m else None


def answer(island: str) -> str:
    return ANSWER.format(island=island)


def _path() -> Path:
    from app.config import settings

    return Path(settings.ferry_book_file)


def record(island: str) -> None:
    from app.config import settings

    path = _path()
    try:
        rows = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        rows = []
    rows.append([round(time.time()), settings.app_env, island])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False))
    os.replace(tmp, path)


def counts() -> dict[str, int]:
    try:
        rows = json.loads(_path().read_text())
    except (FileNotFoundError, ValueError):
        return {}
    out: dict[str, int] = {}
    for _, _, island in rows:
        out[island] = out.get(island, 0) + 1
    return out
