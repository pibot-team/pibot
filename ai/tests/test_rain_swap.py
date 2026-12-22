import datetime as dt

from app.agent.order import arrange_in_order
from app.agent.rain_swap import swap_rain
from app.agent.validator import check_day
from app.sample import load_places, place_by_id
from app.schemas import tools as t
from app.schemas.itinerary import Trip
from app.tools.mock import MockToolbox

DATE = dt.date(2026, 11, 3)
REQ = t.TripRequest(region="jeju", start_date=DATE, end_date=DATE)


def trip_of(*ids):
    tools = MockToolbox()
    day, _ = arrange_in_order(tools, DATE, dt.time(9, 0), [place_by_id(i) for i in ids], lunch=False)
    return Trip(region="jeju", start_date=DATE, end_date=DATE, days=[day])


def rain_errors(trip, rainy):
    return [v for v in check_day(trip.days[0], rainy) if v.type == "rain_outdoor" and v.severity == "error"]


def test_outdoor_in_rain_becomes_nearby_indoor():
    trip = trip_of("jeju-018")  # 카멜리아힐 (실외)
    rainy = set(range(8, 20))
    assert rain_errors(trip, rainy)
    out = swap_rain(trip, {DATE: rainy}, REQ, MockToolbox(), load_places())
    assert rain_errors(out, rainy) == []
    stops = out.days[0].stops
    assert len(stops) == 1 and stops[0].place.indoor == "indoor"
    assert stops[0].place.id != "jeju-018"


def test_no_indoor_nearby_drops_the_stop():
    trip = trip_of("jeju-018")
    rainy = set(range(8, 20))
    outdoor_only = tuple(p for p in load_places() if p.indoor != "indoor")
    out = swap_rain(trip, {DATE: rainy}, REQ, MockToolbox(), outdoor_only)
    assert out.days[0].stops == []


def test_dry_day_untouched():
    trip = trip_of("jeju-018")
    assert swap_rain(trip, {DATE: set()}, REQ, MockToolbox(), load_places()) == trip
