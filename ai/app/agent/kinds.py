"""장소를 식사·카페·관광으로 나누기.

DB(관광공사) 분류는 카페도 '음식점'이다. 카페는 점심이 아니라 관광지처럼 일정 칸 하나로 쓴다.
"""

import re

from app.schemas.itinerary import Place

MEAL_CATEGORY = "음식점"
CAFE_TAGS = {"카페", "베이커리", "디저트"}
CAFE_NAME = ("카페", "커피", "coffee", "cafe", "베이커리", "bakery")
# 카페 태그가 있어도 밥을 파는 곳 (예: 스테이크·파스타집에 카페 태그)
FOOD_TAGS = {"식당", "레스토랑", "브런치", "한식", "양식", "중식", "일식", "분식"}


def is_cafe(p: Place) -> bool:
    if p.category != MEAL_CATEGORY:
        return False
    tags = set(p.tags)
    if tags & FOOD_TAGS:
        return False
    name = p.name.lower()
    # '서귀포카페', '오션뷰카페' 처럼 앞에 말이 붙은 태그도 카페
    return (bool(tags & CAFE_TAGS) or any(tag.endswith("카페") for tag in tags)
            or any(w in name for w in CAFE_NAME))


def is_meal(p: Place) -> bool:
    return p.category == MEAL_CATEGORY and not is_cafe(p)


# 배를 타야 가는 섬. 렌터카 일정 자동 후보에서 뺀다 (데이터는 남겨 둠. 배편 여행은 지원하지 않는다)
# 위도·경도 범위 (남, 북, 서, 동). 본섬 해안 장소가 안 섞이는 것을 12/14 확인
ISLANDS = {
    "추자도": (33.8, 34.1, 126.1, 126.5),
    "우도": (33.48, 33.53, 126.93, 126.98),
    "가파도": (33.15, 33.18, 126.26, 126.28),
    "마라도": (33.11, 33.13, 126.26, 126.28),
    "비양도": (33.40, 33.42, 126.22, 126.24),
    "차귀도": (33.30, 33.32, 126.14, 126.16),
}


def island_of(p: Place) -> str | None:
    return next((name for name, (s, n, w, e) in ISLANDS.items() if s <= p.lat <= n and w <= p.lng <= e), None)


def on_island(p: Place) -> bool:
    return island_of(p) is not None


# 관광 데이터에 섞인 생활 시설. 일정 자동 후보에서 뺀다 (데이터는 남김). 12/22 사용자가 고른 범위:
# 병원·의원·약국, 애견 미용·호텔, 운동 시설. "올리브영 제주한라병원점" 같은 지점 이름은 빼지 않는다
NOT_SIGHT = re.compile(r"병원(?!점)|의원|약국|치과|애견미용|애견호텔|미용실|필라테스|헬스|피트니스|크로스핏|짐$|짐\s")


def not_sight(p: Place) -> bool:
    return p.category != MEAL_CATEGORY and bool(NOT_SIGHT.search(p.name))


def new_pick_ok(p: Place) -> bool:
    """재계획·빈 시간에 새로 추천해도 되는 곳. 섬, 입구 확인이 필요한 곳, 생활 시설은 뺀다 (이미 일정에 있으면 그대로)."""
    return not on_island(p) and not p.access_check and not not_sight(p)


def kind(p: Place) -> str:
    """LLM 에 보여 줄 분류. 카페는 '카페'로."""
    return "카페" if is_cafe(p) else (p.category or "-")
