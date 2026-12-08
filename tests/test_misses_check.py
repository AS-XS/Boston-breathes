from datetime import date

import numpy as np
import polars as pl

from boston_breathes import misses_check as mk
from boston_breathes import model_comparison as mc
from boston_breathes.paths import PROCESSED


def test_weekly_snow_averages_depth_and_counts_covered_days():
    rows = ['"STATION","DATE","SNWD"'] + [f'"{mk.SNOW_STATION}","2015-02-{d:02d}","{v}"'
                                          for d, v in zip(range(9, 16), [0, 30, 30, 20, 100, "", 50])]
    out = mk.weekly_snow("\n".join(rows))
    assert out["week_start"].to_list() == [date(2015, 2, 9)]
    row = out.row(0, named=True)
    assert row["snow_depth_cm"] == round(230 / 6 / 10, 2) and row["snow_cover_days"] == 4
    assert row["snow_days_reported"] == 6


def test_weekly_covid_interpolates_weeks_with_few_hospitals():
    rows = ['"weekendingdate","totalconfc19newadm","totalconfc19newadmhosprep"',
            '"2024-04-27T00:00:00.000","100.0","80"', '"2024-05-04T00:00:00.000","3.0","1"',
            '"2024-05-11T00:00:00.000","300.0","80"']
    out = mk.weekly_covid("\n".join(rows))
    assert out["week_start"].to_list() == [date(2024, 4, 22), date(2024, 4, 29), date(2024, 5, 6)]
    assert out[mk.COVID].to_list() == [0.1, 0.2, 0.3]
    assert out["covid_interpolated"].to_list() == [False, True, False]


def test_trend_bends_at_every_knot():
    df = pl.DataFrame({"week_start": [date(2015, 1, 5) + (date(2015, 1, 12) - date(2015, 1, 5)) * i
                                      for i in range(30)]})
    t = mk.trend(df, 13)
    assert len(t) == 3  # time, and bends at weeks 13 and 26
    assert np.allclose(t[0], np.arange(30)) and t[1][13] == 0 and t[1][14] == 1 and t[2][27] == 1


def test_variants_give_trees_one_time_column():
    df = pl.DataFrame({"week_start": [date(2015, 1, 5), date(2015, 1, 12)], "snow_depth_cm": [1.0, 0.0],
                       "snow_cover_days": [3, 0], mk.COVID: [0.0, 0.0]})
    linear, trees = mk.variants(df, mc.WEEKS), mk.variants(df, mc.TREES)
    assert linear["without"] == [] and len(linear) == 1 + len(mk.TREND_WEEKS) + 3
    assert len(trees) == 1 + 1 + 3 and len(trees["trend: the time itself"]) == 1


def test_processed_misses_check():
    out = pl.read_csv(PROCESSED / "misses_check.csv")
    per_target = 2 * (1 + len(mk.TREND_WEEKS) + 3) + (1 + 1 + 3)
    assert len(out) == len(mc.TARGETS) * per_target
    base = out.filter(pl.col("input") == "without")
    assert len(base) == len(mc.TARGETS) * len(mk.FAMILIES) and (base["change_pct"] == 0).all()
    assert ((out["change_pct_low"] <= out["change_pct"] + 1e-3) & (out["change_pct"] <= out["change_pct_high"] + 1e-3)).all()
    st = pl.read_csv(PROCESSED / "misses_structure.csv")
    assert len(st) == len(mc.TARGETS) * (1 + mk.TOP_MONTHS)
    every = st.filter(pl.col("item") == "all weeks")
    assert every["month_mean_share_pct"].is_between(0, 100).all() and every["lag1_correlation"].is_between(-1, 1).all()
    weekly = pl.read_csv(PROCESSED / "misses_inputs_weekly.csv")
    assert weekly.select(mk.SNOW + [mk.COVID]).null_count().sum_horizontal()[0] <= 10  # only weeks after the series end
