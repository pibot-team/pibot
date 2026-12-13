# 배포 체크리스트

베타 서버(ai)를 올리기 전에 하나씩 확인한다.

## 환경 변수

- [ ] `APP_ENV=beta` — 안 넣으면 기본값 `dev`라서 베타 사용자 요청도 개발 몫(하루 1,000건)에서 빠진다
- [ ] `BETA_STARTED=true` — 베타를 연 뒤 개발·평가 몫을 500건으로 줄여 베타 몫을 지킨다 (개발 컴퓨터의 `.env`에도)
- [ ] `KAKAO_REST_API_KEY`, `ANTHROPIC_API_KEY`, `DATA_GO_KR_KEY`, `DATABASE_URL`, `INTERNAL_API_KEY` — `.env`에만, 커밋 X

## 카카오 길찾기

- [ ] 하루 무료 5,000건. 예산은 지난 24시간 기준: 베타 4,000 / 개발·평가 1,000 (베타 시작 뒤 500), 사용자당 150
- [ ] 예산 장부 파일(`KAKAO_BUDGET_FILE`, 기본 `.kakao_budget.json`)은 서버 한 대 기준이다. 서버를 여러 대 띄우면 각자 세서 합이 넘을 수 있다
- [ ] 카카오 응답은 저장하지 않는다 (요청 안에서만 쓰고 버림)

## Claude 비용

- [ ] 크레딧 잔액 확인 (콘솔 결제 페이지). 일정 만들기 Sonnet 1건에 약 0.06달러
- [ ] 일정 만들기는 사용자당 3번 (`PLAN_USER_CAP`, 넘으면 429). 만들 때마다 토큰·비용이 `PLAN_BOOK_FILE`(기본 `.plan_book.json`)에 남는다

## 백엔드

- [ ] `/agent/plan-trip`, `/agent/replan` 을 부를 때 `X-User-Id` 를 백엔드가 로그인 사용자 id로 덮어써서 보낸다. 앱에서 온 값을 그대로 넘기면 사용자당 상한을 우회할 수 있다
