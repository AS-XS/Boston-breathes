import numpy as np
import pytest

from boston_breathes import model_comparison as mc
from boston_breathes import model_search as ms
from boston_breathes import stack_checks as sc


def test_the_sets_differ_only_by_the_student_inputs():
    df = mc.prepare(ms.weekly_table(), "MBTA total")
    every, index, weather = (sc.set_columns(df, s) for s in sc.SETS)
    assert every == ms.input_columns(df, ms.INPUTS[1])
    assert set(every) - set(weather) == {"presence_index", *sc.STUDENT_DETAIL, *ms.university_columns(df)}
    assert index == ["presence_index", *weather] and len(weather) == len(ms.EXTRA) - len(sc.STUDENT_DETAIL)


def test_rmse_ratio_resamples_whole_months():
    rng = np.random.default_rng(0)
    months = np.repeat(np.arange(20), 4).astype(str)
    counts, which = sc.month_draws(months, draws=200)
    assert counts.shape == (200, 20) and (counts.sum(axis=1) == 20).all()
    se = rng.random(80)
    assert sc.rmse_ratio(se, se, np.arange(80), counts, which) == pytest.approx((1, 1, 1))
    assert sc.rmse_ratio(2 * se, se, np.arange(80), counts, which) == pytest.approx((np.sqrt(2),) * 3)
    rows = np.arange(0, 80, 3)
    assert sc.rmse_ratio(se, 1 + se, rows, counts, which)[0] == pytest.approx(
        np.sqrt(se[rows].mean() / (1 + se[rows]).mean()))


def test_intervals_from_other_months_cover_as_often_as_their_level():
    rng = np.random.default_rng(0)
    weeks = np.arange("2015-01-05", "2023-01-02", 7, dtype="datetime64[D]")
    months = weeks.astype("datetime64[M]").astype(str)
    noisy = np.arange(len(weeks)) % 3 == 0
    residual = rng.normal(0, np.where(noisy, 3.0, 1.0))
    pooled = np.abs(residual) <= sc.interval_half_widths(residual, weeks, months, np.zeros(len(weeks)), 0.8)
    grouped = np.abs(residual) <= sc.interval_half_widths(residual, weeks, months, noisy.astype(int), 0.8)
    assert pooled.mean() == pytest.approx(0.8, abs=0.04)
    # Pooled errors give the noisy weeks too narrow an interval; errors of their own kind do not.
    assert pooled[noisy].mean() < 0.7 and grouped[noisy].mean() == pytest.approx(0.8, abs=0.06)
    assert grouped[~noisy].mean() == pytest.approx(0.8, abs=0.05)
