import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_eval", ROOT / "scripts" / "run_eval.py")
run_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_eval)


def test_datasets_size():
    assert len(run_eval.load("requests.json")) == 30
    assert len(run_eval.load("gap_requests.json")) == 20


def test_run_small_set(tmp_path):
    result = run_eval.run(run_eval.load("requests.json")[:3],
                          run_eval.load("gap_requests.json")[:3])
    trips, gaps = result["trips"], result["gaps"]

    assert trips["requests"] == 3
    assert {"days", "violation_rate", "thin_days", "errors_by_type", "warnings_by_type"} <= set(trips)
    assert 0 <= trips["violation_rate"] <= 1
    assert gaps["cases"] == 3
    assert {"on_time_rate", "empty_cases"} <= set(gaps)
    assert 0 <= gaps["on_time_rate"] <= 1

    path = run_eval.save(result, tmp_path)
    assert path.parent == tmp_path
    assert run_eval.report(result)


def test_rain_by_date_and_thin_days():
    base = {"id": "x", "region": "jeju", "start_date": "2026-11-13", "end_date": "2026-11-14",
            "pace": "relaxed", "preferences": ["바다"]}
    all_day = list(range(24))
    wet = {**base, "rain_by_date": {"2026-11-14": {"east": all_day, "west": all_day}}}
    trips = run_eval.eval_trips([base, wet])
    dry, rainy = trips["per_request"]
    assert dry["stops"] >= rainy["stops"]
    assert trips["thin_days"] == dry["thin_days"] + rainy["thin_days"]

    tools = run_eval.toolbox(None, {"2026-11-14": {"east": [9]}})
    east = run_eval.t.LatLng(lat=33.45, lng=126.9)
    assert tools.rainy_hours(east, run_eval.dt.date(2026, 11, 14)) == {9}
    assert tools.rainy_hours(east, run_eval.dt.date(2026, 11, 13)) == set()
