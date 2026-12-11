"""장소를 식사·카페·관광으로 나누기.

DB(관광공사) 분류는 카페도 '음식점'이다. 카페는 점심이 아니라 관광지처럼 일정 칸 하나로 쓴다.
"""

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


# 추자도는 본섬에서 배로 2시간 넘게 걸려 렌터카 일정에 못 넣는다 (본섬은 북위 33.57 아래)
CHUJA_LAT = 33.8


def on_chuja(p: Place) -> bool:
    return p.lat > CHUJA_LAT


def kind(p: Place) -> str:
    """LLM 에 보여 줄 분류. 카페는 '카페'로."""
    return "카페" if is_cafe(p) else (p.category or "-")
