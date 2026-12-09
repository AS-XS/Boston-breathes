from datetime import date, timedelta

import numpy as np
import polars as pl

from boston_breathes import population_pooled as pp
from boston_breathes.paths import PROCESSED


def synthetic(period: str, k: float, start: date, rng: np.random.Generator) -> pl.DataFrame:
    n = 120
    out = rng.uniform(-0.4, 0.6, n)
    summer = np.where(np.arange(n) % 4 == 0, out, 0.0)
    breaks = out - summer
    weekday = 0.1 + k * out + rng.normal(0, 0.01, n)
    weekend = -0.2 + k * (0.8 * summer + 0.6 * breaks) + rng.normal(0, 0.01, n)
    return pl.DataFrame({"week_start": [start + timedelta(weeks=i) for i in range(n)], "period": period,
                         "weekday": weekday, "weekend": weekend, "out_dev": out, "summer_dev": summer,
                         "breaks_dev": breaks})


def test_fit_recovers_shared_shares_with_a_k_for_each_period():
    rng = np.random.default_rng(0)
    df = pl.concat([synthetic(pp.PERIODS[0], -7.0, date(2022, 1, 3), rng),
                    synthetic(pp.PERIODS[1], -5.0, date(2016, 1, 4), rng)])
    theta = pp.fit(df, own_k=True)
    assert np.allclose(theta[:4], [0.8, 0.6, -7.0, -5.0], atol=0.02)


def test_processed_population_pooled():
    out = pl.read_csv(PROCESSED / "population_pooled_shares.csv")
    assert set(out["fit"]) == {*pp.FITS, "2022-2025 minus 2016-2019"}
    assert ((out["low"] <= out["estimate"]) & (out["estimate"] <= out["high"])).all()
    both = out.filter(pl.col("fit") == "both periods, a k for each")
    assert both["weeks"].unique().to_list() == [418]
