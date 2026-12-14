from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    data_go_kr_key: str = ""
    visitjeju_api_key: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    database_url: str = ""
    kakao_rest_api_key: str = ""
    # 카카오 길찾기 하루 예산 (app/tools/budget.py). app_env: dev / eval / beta
    app_env: str = "dev"
    kakao_daily_total: int = 5000
    kakao_dev_cap: int = 1000
    # 베타를 시작하면 개발·평가 상한을 낮춘다
    beta_started: bool = False
    kakao_dev_cap_in_beta: int = 500
    # 베타 사용자 한 명당 최근 24시간 상한. 넘으면 어림값으로
    kakao_user_cap: int = 150
    kakao_budget_file: str = ".kakao_budget.json"
    # 일정 만들기 사용자당 횟수 상한 (베타 기간 전체)과 비용 장부 (app/tools/plans.py)
    plan_user_cap: int = 3
    plan_book_file: str = ".plan_book.json"
    # 배편 섬을 일정에 넣어 달라는 요청 수 (말 내용은 안 남김)
    ferry_book_file: str = ".ferry_requests.json"

    # Spring 백엔드 주소와 서버 간 호출용 키
    backend_url: str = "http://localhost:8080"
    internal_api_key: str = ""


settings = Settings()
