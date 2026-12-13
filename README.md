<p align="center">
  <img src="docs/brand/pibot-icon-512.png" width="140" alt="Pibot">
</p>

<h1 align="center">Pibot</h1>

<p align="center">여행 전에는 일정을 짜 주고, 여행 중에 계획이 틀어지면 고쳐 주고, 일정 사이 빈 시간은 채워 주는 여행 AI 에이전트.</p>

## 피봇

<table align="center">
  <tr>
    <td align="center"><img src="docs/brand/pibot/pibot-wave-animated.svg" width="140" alt="인사하는 피봇"></td>
    <td align="center"><img src="docs/brand/pibot/pibot-planning-animated.svg" width="140" alt="일정 짜는 피봇"></td>
    <td align="center"><img src="docs/brand/pibot/pibot-rain-animated.svg" width="140" alt="비 오는 날 피봇"></td>
    <td align="center"><img src="docs/brand/pibot/pibot-sunset-animated.svg" width="140" alt="노을 보는 피봇"></td>
  </tr>
  <tr>
    <td align="center">안녕하세요</td>
    <td align="center">일정 짜는 중</td>
    <td align="center">비 오면 다시 짜기</td>
    <td align="center">노을 보러 가요</td>
  </tr>
</table>

## 하는 일

| 언제 | 무엇을 | 예 |
| --- | --- | --- |
| 여행 전 | 날짜·취향·비행기 시간대로 렌터카 일정 짜기 | 2박 3일, 첫날 오전 도착, 바다·카페 |
| 여행 중 | 계획이 틀어지면 남은 일정을 다시 짠 선택지 2~3개 | 비, 늦음, 웨이팅, 피곤, 문 닫음 |
| 일정 사이 | 다음 일정까지 남은 시간에 다녀올 곳 | "시간 남는데 뭐 하지" |

사용자는 버튼이 아니라 채팅으로 말한다. "비 와", "30분 늦을 것 같아", "첫 번째로 할게"를 상황과 선택으로 알아듣는다.

## 시스템 아키텍처

```mermaid
flowchart TB
    App["앱 · React Native"] -->|REST| BE["backend · Spring Boot"]
    BE -->|"/agent/* · /tools/*"| API

    subgraph AI["ai · FastAPI"]
        API["API 층<br/>요청·응답 형식 검사 (Pydantic)"]
        subgraph Agent["에이전트 층"]
            Plan["일정 짜기<br/>LangGraph"]
            Replan["재계획<br/>도구 호출 루프"]
            Under["채팅 이해"]
        end
        Check["검사기<br/>휴무·영업시간·입장 마감·이동·비·예산·일정 시간"]
        Tools["도구 층<br/>장소 검색 · 방문 순서 · 빈 시간"]
        Rule["규칙 대체<br/>LLM 실패·시간 초과 시"]
        API --> Agent
        Plan --> Check
        Replan --> Check
        Agent --> Tools
        Agent -.-> Rule
    end

    Agent <-->|Messages API| Claude["Claude<br/>Sonnet · Haiku"]
    Tools --> DB[("PostgreSQL + pgvector<br/>장소 4,509곳")]
    Tools -->|"/internal/tools/*"| BE
    BE --- Ext["카카오 길찾기 · 기상청 예보 · 주차"]
```

- **backend**: 앱 API, 길찾기·날씨·주차 도구 (캐시, 호출 한도)
- **ai**: 일정 짜기, 재계획, 채팅 이해, 장소 검색, 일정 검사
- 서버 간 명세는 이 레포의 [`docs/api`](docs/api)가 원본이다. 코드에서 만들고, 코드와 다르면 CI가 실패한다

### 요청 흐름: 여행 중 "비 와"

```mermaid
sequenceDiagram
    actor U as 사용자
    participant A as 앱
    participant B as backend
    participant AI as ai
    participant C as Claude

    U->>A: "비 와"
    A->>B: 채팅 + 지금 위치·일정
    B->>AI: POST /agent/understand
    AI->>C: 상황 나누기 (Haiku)
    C-->>AI: rain
    AI-->>B: kind=rain, event
    B->>AI: POST /agent/replan
    loop 도구 호출 (최대 8번)
        AI->>C: 남은 일정 + 비 예보
        C-->>AI: find_places / make_option
        AI->>AI: 순서 다시 짜기 + 검사기
    end
    AI-->>B: 검사 통과한 선택지 2~3개
    B-->>A: 선택지 카드
    U->>A: "첫 번째로 할게"
    A->>B: 채팅
    B->>AI: POST /agent/understand
    AI-->>B: kind=choose, option_index=0
```

## 설계 원칙

1. **LLM은 고르고, 시간 계산과 검사는 코드가 한다.** LLM은 후보 목록에서 장소 id와 방문 순서만 정한다. 도착 시각, 영업시간, 이동시간, 식사 시간은 코드가 계산하고 검사한다.
2. **검사를 통과할 때까지 고친다.** 휴무·영업시간 밖·입장 마감·이동시간 부족·비 오는 실외·예산 초과가 있으면 문제를 알려 주고 다시 고른다 (최대 3번).
3. **LLM이 안 되면 규칙으로.** 키가 없거나, 응답이 늦거나(15~60초), 말이 안 되는 답(없는 id, 없는 선택지)을 주면 같은 도구를 규칙으로 부른다.

## 일정 짜기

```mermaid
flowchart LR
    S([요청]) --> select["select<br/>후보를 만들고<br/>LLM이 장소·순서 고름"]
    select --> arrange["arrange<br/>순서대로 시각 붙이기"]
    arrange --> validate["validate<br/>규칙 검사"]
    validate -->|오류| fix["fix<br/>문제 장소 빼고<br/>이유를 알려 줌"]
    fix --> select
    validate -->|통과| E([일정])
```

- **후보**: 날짜마다 구역(서·동·남·제주시)을 정하고, 취향 벡터 검색 점수 순으로 관광지 20곳·식당 8곳을 LLM에 보여 준다. 비 예보가 있으면 실내를 먼저
- **하루 일정 시간**: 첫날·마지막 날은 비행기 시간대(오전·점심쯤·오후·저녁)에서 렌터카·공항 이동 시간을 빼고 정한다
- **분량**: 관광지 수는 저녁 전까지 남는 시간으로 정하고, 여행 강도는 상한(여유 4·보통 5·빡빡 6곳)으로만 쓴다. 점심 11:30~13:30, 저녁 17:30~19:30
- **검사기**는 일정 짜기와 여행 중 재계획이 같이 쓴다. 다시 짠 일정도 같은 규칙을 통과해야 선택지로 나간다

## 여행 중 재계획

```mermaid
flowchart LR
    M["채팅 한 줄<br/>'비 와'"] --> U["understand<br/>상황·선택·질문 나누기"]
    U --> R["replan<br/>남은 일정 다시 짜기"]
    R --> O["선택지 2~3개<br/>검사 통과한 것만"]
```

- LLM이 도구를 골라 부르는 루프: `find_places`(이날 여는 근처 대안) → `make_option`(바꾸고 순서를 다시 짠 뒤 검사) → `finish`(선택지 문구)
- 이미 지난 일정과 사용자가 예약한 일정은 바꾸지 않는다. 식사는 그 끼니 시간 안에서만 옮긴다
- 바꾼 장소까지 이동은 40분까지. 비 피하려고 섬 반대편까지 가는 안은 내지 않는다
- 상황별 기본 선택지: 늦음(뒤로 밀기 / 하나 빼기), 웨이팅(기다리기 / 근처로), 피곤(카페에서 쉬기 / 일찍 마무리), 문 닫음(근처 같은 종류 / 빼기)

## 일정 데이터 모델

일정 짜기, 검사기, 재계획, 앱이 모두 이 형식을 주고받는다 ([`ai/app/schemas/itinerary.py`](ai/app/schemas/itinerary.py)).

```mermaid
classDiagram
    direction LR
    Trip "1" --> "*" Day
    Day "1" --> "*" Stop
    Day "1" --> "*" Leg
    Stop --> Place
    class Trip {
        start_date, end_date
        mode: car / transit / walk
        budget
    }
    class Day {
        date
        start_at, end_at  비행기 시간대로 정한 일정 시간
    }
    class Stop {
        start, end
        fixed  사용자가 예약한 일정
        meal: lunch / dinner
        cost
    }
    class Leg {
        mode, minutes  앞 일정에서 다음 일정까지
    }
    class Place {
        id, name, lat, lng, category
        indoor: indoor / outdoor / mixed / unknown
        hours  기간·요일별 규칙, 모르면 null
        closed_weekdays, other_closures
        parking, fee, typical_stay_minutes
    }
```

DB는 `places`(장소와 파싱한 영업시간·실내외)와 `place_search`(검색 글, 768차원 임베딩, 원문 해시) 두 테이블이다. 백엔드는 읽기만 한다.

## 장소 데이터

| 단계 | 방법 |
| --- | --- |
| 수집 | 한국관광공사 TourAPI 제주 4,509곳 |
| 영업시간·휴무 | 원문을 기간·요일별 규칙으로 파싱 (Claude Haiku), 명절·공휴일 휴무 계산 |
| 실내·실외 | 규칙이 확신하는 곳은 규칙, 나머지만 Claude Haiku |
| 검색 | 장소 글을 gemini-embedding-001(768차원)로 임베딩, pgvector HNSW 코사인 검색 |
| 갱신 | 관광공사 수정 시각으로 바뀐 곳만 다시 받고, 원문이 바뀐 곳만 다시 파싱·임베딩 |

## API

ai가 제공 (backend가 호출) · [ai.openapi.json](docs/api/ai.openapi.json)

| | 경로 | 하는 일 |
| --- | --- | --- |
| POST | `/agent/plan-trip` | 조건으로 일정 만들기 |
| POST | `/agent/understand` | 채팅 한 줄을 상황·선택·질문으로 알아듣기 |
| POST | `/agent/replan` | 여행 중 상황에 맞춰 남은 일정 선택지 2~3개 |
| POST | `/agent/fill-gap` | 남은 시간 안에 다녀올 곳 3개 |
| POST | `/tools/search-places` | 취향·조건으로 장소 찾기 (RAG) |
| POST | `/tools/validate-trip` | 일정 규칙 위반 찾기 |

backend가 제공 (ai가 호출) · [backend-tools.openapi.json](docs/api/backend-tools.openapi.json)

| | 경로 | 하는 일 |
| --- | --- | --- |
| POST | `/internal/tools/travel-time` | 두 지점 이동시간·거리 |
| POST | `/internal/tools/optimize-route` | 방문 순서와 도착 시각 |
| POST | `/internal/tools/weather` | 시간대별 강수확률·강수량 |
| POST | `/internal/tools/parking` | 근처 주차장 |
| POST | `/internal/tools/place-detail` | 장소 상세 |

<details>
<summary>예시: 일정 만들기 (<code>POST /agent/plan-trip</code>)</summary>

요청

```json
{
  "region": "제주",
  "start_date": "2026-12-17",
  "end_date": "2026-12-19",
  "preferences": ["바다", "카페"],
  "pace": "normal",
  "arrive_part": "morning",
  "depart_part": "afternoon"
}
```

응답 (일부만 줄임)

```json
{
  "trip": {
    "days": [
      {
        "date": "2026-12-17",
        "start_at": "11:00",
        "end_at": "21:00",
        "stops": [
          { "start": "12:00", "end": "13:00", "meal": "lunch", "place": { "name": "바다를본돼지", "indoor": "indoor" } },
          { "start": "13:16", "end": "13:56", "meal": null, "place": { "name": "협재해수욕장", "indoor": "outdoor" } }
        ],
        "legs": [{ "mode": "car", "minutes": 16 }]
      }
    ]
  },
  "violations": [
    { "type": "no_parking", "severity": "warning", "message": "김녕 청굴물은(는) 주차장이 없음. 근처 주차장 확인 필요" }
  ]
}
```

전체 형식은 [ai.openapi.json](docs/api/ai.openapi.json).

</details>

## 평가

판단을 LLM에 맡길지 규칙으로 할지는 정답 라벨을 만들어 재고 정했다. 개발용과 시험용을 나누고, 시험용은 방식을 고정한 뒤 한 번만 쟀다.

**영업시간 파싱** (시험용 100곳, 네 항목 모두 맞아야 정답) · [자세히](eval/hours)

| 방식 | 전체 일치 | 100곳 비용 |
| --- | --- | --- |
| Claude Haiku | **88%** | $0.028 |
| 규칙만 | 78% | 0 |

**실내·실외 판정** (시험용 80곳) · [자세히](eval/indoor)

| 방식 | 정확도 | LLM 호출 |
| --- | --- | --- |
| 규칙 + Haiku | **92.5%** | 24 |
| Haiku만 | 88.8% | 80 |
| 규칙만 | 68.8% | 0 |

**일정 짜기: 3조건 비교** (요청 19건 × 3회, 여행일 111일. 이동시간은 카카오 길찾기 기준, 2026-12-13) · [자세히](eval/baseline)

같은 요청을 세 방식으로 짜고 같은 검사기로 채점했다. 도구는 휴무일·영업시간·실제 이동시간을 알려 주고, 검사기는 짠 일정을 확인해 문제가 있는 날만 다시 고르게 한다.

| 방식 | 오류 있는 날 | 휴무·영업시간·입장 마감 위반 | 이동시간 부족 | 영업시간 모르는 장소 |
| --- | --- | --- | --- | --- |
| LLM 단독 | 88.3% (98/111일) | 42건 | 180구간 | 9.8% |
| LLM + 도구 | 8.1% (9/111일) | **0건** | **0구간** | 1.6% |
| LLM + 도구 + 검사기 | **2.7%** (3/111일) | **0건** | **0구간** | 1.6% |

- 도구만 붙여도 시간 관련 오류가 사라진다. 남은 오류는 모두 비 예보 시간의 실외 장소였고, 검사기가 이를 13건에서 4건으로 줄였다.
- 검사기는 빠진 저녁도 채운다. 저녁이 있는 날이 73%에서 95%가 됐다.
- LLM은 Claude Sonnet 5.5. 플래너 57회 실행에 약 3.5달러, 1회 평균 2.3번 호출.
- LLM 단독은 2026-11-25 실행 결과를 다시 채점했다. 그때 요청에는 저녁 조건이 없어서, 저녁·하루 길이는 LLM 단독과 비교하지 않는다.
- 예산 한도로 30건 중 19건만 3회를 채웠고, 세 방식 모두 같은 19건으로 비교했다.
- **옛 구조 기준 숫자다.** 이 비교는 후보 구간까지 카카오로 재고 응답을 저장해 다시 쓰던 때 쟀다. 2026-12-13부터는 카카오 응답을 저장하지 않고, 보수적 어림(직선거리 기준 ×1.2+5분)으로 짠 뒤 최종 구간만 실시간으로 확인한다. 새 구조로는 아직 다시 재지 않았다.

## 기술적 의사결정과 문제 해결

**LLM에 일정을 통째로 맡기지 않은 이유**
- 문제: Claude Sonnet에 장소를 자유롭게 고르게 했더니(요청 30건 × 3회), 휴무·영업시간 밖·입장 마감 위반이 70건 나왔다. 이동시간이 모자란 구간도 281번
- 해결: LLM은 후보 중에서 고르고 순서만 정하게 하고, 시각 계산과 검사는 코드가 한다. 검사기를 거친 에이전트는 같은 위반이 0건, 이동시간 부족도 0건

**영업시간 파싱은 LLM, 실내·실외는 규칙 + LLM**
- 영업시간: 규칙 파서가 개발용 100%에서 시험용 78%로 떨어졌다. 처음 보는 표현(유동적, 매표 마감, 둘째 주)을 놓쳐서다. 규칙이 확신하면서 틀려서 규칙 + LLM도 효과가 없었고, Haiku만 쓰는 쪽(88%)으로 정했다
- 실내·실외: 규칙이 확신할 때만 답하고 나머지를 넘기게 했더니 규칙 + Haiku가 92.5%로 가장 높고 LLM 호출은 1/3

**하루 일정이 15~16시에 끝나던 문제**
- 원인: 하루 관광지 수를 강도로만 정하고 저녁 식사가 없었다
- 해결: 저녁 식당을 따로 고르고, 관광지 수는 저녁 전까지 남는 시간으로 정한다. 강도는 상한으로만 쓴다. 첫날·마지막 날은 비행기 시간대로 시작과 끝을 정하고, 이 제한을 일정 형식(`Day.start_at`, `end_at`)에 넣어 재계획도 같은 제한을 지키게 했다

**재계획에서 저녁이 오후로 당겨지던 문제**
- 원인: 남은 일정 순서를 이동시간이 가장 짧은 쪽으로 고르다 보니 저녁 식당이 관광지보다 앞에 왔다. 17시에 저녁을 먹고 밤에 해변에 가는 선택지가 나왔다
- 해결: 저녁은 17:30 뒤 마지막 자리에만 둔다. 식당을 바꾸면 원래 끼니를 물려받는다

**실제 Claude로 돌려 보고 찾은 문제**
- "첫 번째로 할게"를 두 번째 선택지로 읽었다. 목록을 0번부터 보여 줬기 때문. 1번부터 보여 주고 코드에서 1을 뺀다
- 응답이 안 오면 SDK 기본값대로 10분을 기다렸다. 채팅 15초, 재계획 30초, 일정 짜기 60초에서 끊고 규칙으로 넘긴다

## 기술 스택

| | |
| --- | --- |
| AI 서버 | Python, FastAPI, LangGraph, Pydantic |
| LLM | Claude Sonnet (장소 고르기·재계획), Claude Haiku (채팅 이해·파싱) |
| 검색 | PostgreSQL, pgvector, Gemini 임베딩 |
| 백엔드 | Spring Boot |
| 앱 | React Native (Expo) |
| 테스트 | pytest, 실제 DB·API로 처음부터 끝까지 돌려 보는 점검 스크립트, GitHub Actions (린트·테스트·명세 일치) |

## 폴더

```
ai/      AI 서버 (agent: 일정·재계획, hours: 영업시간, indoor: 실내외, rag: 검색, schemas: 일정 형식)
data/    장소 수집·정리 스크립트
eval/    평가 데이터와 스크립트
docs/    API 명세, 세팅, 브랜치 규칙, 브랜드
```

## 실행

[로컬 세팅](docs/setup.md) 참고.

```bash
cp .env.example .env      # 키 채우기
docker compose up -d db
cd ai && pip install -e ".[dev,agent]"
uvicorn app.main:app --reload
pytest
```

| 환경 변수 | 쓰는 곳 | 용도 |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | ai | Claude (없으면 규칙으로 돈다) |
| `DATABASE_URL` | ai | 장소 DB (없으면 샘플 장소) |
| `DATA_GO_KR_KEY` | ai | 관광공사 TourAPI, 기상청 단기예보 |
| `GEMINI_API_KEY` | ai | 장소 임베딩 |
| `KAKAO_REST_API_KEY` | backend | 카카오 길찾기 |
| `INTERNAL_API_KEY` | 둘 다 | 서버 간 호출 인증 (`X-Internal-Key`) |
| `BACKEND_URL`, `AI_URL` | 둘 다 | 서로의 주소 |
| `APP_ENV` | ai | `dev`(기본)·`eval`·`beta`. 카카오 하루 호출 예산을 어느 몫에서 쓸지 정한다. 베타 서버는 꼭 `beta` |
| `BETA_STARTED` | ai | `true`면 개발·평가 몫을 1,000에서 500으로 줄인다 |

배포할 때 확인할 것은 [docs/deploy.md](docs/deploy.md).

키는 `.env`에만 두고 커밋하지 않는다.

## 팀원

<table align="center">
  <tr>
    <td align="center"><img src="https://github.com/Gwakgarin.png?size=200" width="100"></td>
    <td align="center"><img src="https://github.com/sonyeseul63.png?size=200" width="100"></td>
  </tr>
  <tr>
    <td align="center"><a href="https://github.com/Gwakgarin">곽가린</a></td>
    <td align="center"><a href="https://github.com/sonyeseul63">손예슬</a></td>
  </tr>
  <tr>
    <td align="center"><b>AI · 디자인</b></td>
    <td align="center"><b>백엔드 · 프론트</b></td>
  </tr>
  <tr>
    <td align="center">
      일정 생성·재계획 에이전트<br>
      RAG 장소 검색·평가<br>
      일정 검증 로직<br>
      UI/UX 설계, 로고
    </td>
    <td align="center">
      API·DB 설계 및 구현<br>
      길찾기·날씨·주차 도구<br>
      Expo 앱 화면 개발<br>
      서버 구축 및 배포
    </td>
  </tr>
</table>
