# 로컬 세팅

```
ai/        FastAPI      :8000
db         Postgres + pgvector :5432 (docker)
```

Spring 백엔드(:8080)와 Expo 앱은 [pibot-app](https://github.com/pibot-team/pibot-app) 레포에서 관리한다.

서버끼리 주고받는 형식은 [docs/api](api/README.md) 참고.

## 처음 한 번

```bash
git clone https://github.com/pibot-team/pibot.git
cd pibot
cp .env.example .env    # 받은 API 키 채우기 (.env는 git에 안 올라감)
```

## 한 번에 띄우기 (docker)

```bash
docker compose up --build
```

db와 ai가 뜬다. backend는 자기 레포에서 띄우고 `localhost:5432`로 같은 db에 붙는다.

## DB 테이블 만들기

`places`, `place_search`, `parking_lots`는 ai 쪽 Alembic으로 관리한다. Spring 쪽 테이블은 Flyway가 맡는다.

```bash
docker compose up -d db
cd ai
pip install -e ".[db]"
alembic upgrade head
```

## ai 서버만 직접 띄우기

Python 3.11 이상.

```bash
cd ai
python3 -m venv .venv
source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -e ".[dev]"      # 에이전트까지 쓰면 ".[dev,agent]"
                             # 영업시간 파서 비교까지 하면 ".[dev,db,eval]"
uvicorn app.main:app --reload
```

http://localhost:8000/docs 에서 API를 바로 눌러볼 수 있다.

테스트와 린트:

```bash
cd ai
pytest
ruff check .
```

PR을 올리면 CI에서 같은 걸 돌린다. 둘 다 통과해야 머지할 수 있다.

## 제주 데이터 빈 값 확인

`.env`에 `DATA_GO_KR_KEY`를 넣은 뒤:

```bash
cd ai
source .venv/bin/activate
python ../data/scripts/collect_tourapi.py
```

결과는 `data/raw/jeju_places.json`에 저장되고, 필드별 빈 값 비율이 출력된다.

## 입장료 넣기

관광지 입장료는 TourAPI 반복 정보(`detailInfo2`)에만 있다. 목록을 받은 뒤:

```bash
cd ai
python ../data/scripts/collect_info.py     # 관광지 원문. 한도에 걸리면 다시 돌리면 이어서 받는다
python ../data/scripts/build_places.py
python ../data/scripts/parse_fees.py       # "무료"는 규칙, 나머지는 Claude Haiku (180곳쯤에 약 0.05달러)
```

## 같은 장소 합치기

비짓제주 좌표가 틀리게 찍힌 곳이 있어서, 이름이 같고 주소가 겹치면 거리와 상관없이 한 장소로 합친다. 비짓제주 주소를 먼저 붙인다:

```bash
cd ai
python ../data/scripts/collect_vj_address.py   # visitjeju.json 에 주소 칸을 더한다
python ../data/scripts/build_places.py         # 합쳐진 비짓제주 행은 지운다
python scripts/reindex_places.py               # 합쳐진 곳은 소개글이 붙어서 다시 색인
```

규칙으로 못 찾는 쌍(주소가 동네 이름까지만 있거나 이름 표기가 다른 곳)은 사람이 보고 `data/manual_merge.json`에 적는다. `merge`는 합칠 쌍, `drop`은 뺄 비짓제주 장소다.

## 브레이크타임 넣기

예전에 파싱한 영업시간에는 브레이크타임이 없다. 다시 파싱하지 않고 원문에서 브레이크타임만 읽어 붙인다 (무료):

```bash
cd ai
python ../data/scripts/add_breaks.py --dry-run   # 붙일 곳 수만
python ../data/scripts/add_breaks.py
```

새로 파싱하는 곳은 `parse_places.py`가 브레이크타임까지 뽑는다.

## 공영주차장 넣기

공공데이터포털에서 "전국주차장정보표준데이터" 활용신청을 한 뒤:

```bash
cd ai
python ../data/scripts/collect_parking.py --dry-run   # 개수만
python ../data/scripts/collect_parking.py
```

서귀포시는 등록된 곳이 적다 (2026-12-15 기준 제주시 1,544곳, 서귀포시 113곳).

## API 키

| 변수 | 어디서 | 쓰는 곳 |
| --- | --- | --- |
| `DATA_GO_KR_KEY` | 공공데이터포털 마이페이지 - 일반 인증키. 관광정보·단기예보·출몰시각을 각각 활용신청하면 이 키 하나로 호출 | backend, ai(빈 값 확인) |
| `VISITJEJU_API_KEY` | 비짓제주 오픈API (api.visitjeju.net) | ai |
| `KAKAO_REST_API_KEY` | 카카오 개발자 - 내 애플리케이션 - REST API 키 | backend |
| `ANTHROPIC_API_KEY` | Anthropic Console. 월 사용 한도 걸어 두기 | ai |
| `GEMINI_API_KEY` | Google AI Studio - Get API key. 영업시간 파서 비교용 | ai |
| `INTERNAL_API_KEY` | 아무 긴 문자열. 둘이 같은 값 | backend, ai |

키는 단톡방이나 코드에 붙이지 말고 각자 `.env`에만 둔다.
