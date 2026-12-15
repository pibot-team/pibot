import pytest

from app import parking
from app.config import settings


@pytest.fixture(autouse=True)
def no_keys(monkeypatch, tmp_path_factory):
    # 테스트는 키·네트워크 없이 돈다. .env 에 키가 있어도 외부 API 를 부르지 않게
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "kakao_rest_api_key", "")
    monkeypatch.setattr(settings, "data_go_kr_key", "")
    # 공영주차장은 DB 에 있어도 없어도 결과가 같게 비워 둔다
    monkeypatch.setattr(parking, "load_lots", lambda: ())
    parking.nearest.cache_clear()
    # 장부 파일은 테스트마다 임시 폴더에
    tmp = tmp_path_factory.mktemp("ledger")
    monkeypatch.setattr(settings, "plan_book_file", str(tmp / "plans.json"))
    monkeypatch.setattr(settings, "kakao_budget_file", str(tmp / "kakao.json"))
    monkeypatch.setattr(settings, "ferry_book_file", str(tmp / "ferry.json"))
