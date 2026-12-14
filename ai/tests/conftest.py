import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def no_keys(monkeypatch, tmp_path_factory):
    # 테스트는 키·네트워크 없이 돈다. .env 에 키가 있어도 외부 API 를 부르지 않게
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "kakao_rest_api_key", "")
    monkeypatch.setattr(settings, "data_go_kr_key", "")
    # 장부 파일은 임시 폴더에 (실제 장부를 안 건드리게)
    monkeypatch.setattr(settings, "ferry_book_file", str(tmp_path_factory.mktemp("books") / "ferry.json"))
