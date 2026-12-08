from datetime import date, timedelta

import polars as pl

from boston_breathes import closure_flag_check as cf
from boston_breathes.paths import PROCESSED


def test_line_days_count_closed_study_area_stations_on_each_line():
    flagged = pl.DataFrame({"date": [date(2024, 1, 2)] * 3, "stop_id": ["a", "b", "c"], "closed": [True, True, True]})
    lines = pl.DataFrame({"line": ["Red", "Red", "Green", "Red"], "stop_id": ["a", "b", "b", "c"]})
    area = pl.DataFrame({"stop_id": ["a", "b"]})  # c is outside the study area
    out = {r["line"]: r["closed_stations"] for r in cf.line_days(flagged, lines, area).iter_rows(named=True)}
    assert out == {"Red": 2, "Green": 1}


def test_compare_counts_days_and_finds_the_longest_run():
    days = [date(2024, 7, 1) + timedelta(days=i) for i in range(5)] + [date(2024, 9, 1), date(2023, 7, 1)]
    per_day = pl.DataFrame({"line": "Blue", "date": days, "closed_stations": [2, 3, 2, 2, 1, 4, 5]})
    blue = cf.compare(per_day).filter(pl.col("line") == "Blue").row(0, named=True)
    assert (blue["flagged_days_one_station"], blue["flagged_days_two_stations"]) == (6, 5)
    # The run of two or more stations is July 1-4 (July 5 has one); 2023 does not count.
    assert (blue["longest_run_start"], blue["longest_run_end"], blue["longest_run_days"]) == (
        date(2024, 7, 1), date(2024, 7, 4), 4)
    assert cf.compare(per_day).filter(pl.col("line") == "Red")["flagged_days_one_station"].item() == 0


def test_processed_check_covers_every_line():
    out = pl.read_csv(PROCESSED / "closure_flag_check.csv")
    assert out["line"].to_list() == list(cf.DOCUMENTED)
    assert (out["flagged_days_two_stations"] <= out["flagged_days_one_station"]).all()
