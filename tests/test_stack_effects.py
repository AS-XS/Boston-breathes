import numpy as np
import polars as pl
import pytest

from boston_breathes import model_comparison as mc
from boston_breathes import stack_checks as sc
from boston_breathes import stack_effects as se
from boston_breathes.paths import PROCESSED


def test_resampling_draws_whole_months():
    df = se.table("MBTA total")
    assert se.resample(df, 0).equals(df)
    drawn = se.resample(df, 3)
    assert drawn.columns == df.columns and drawn["block"].n_unique() < df["block"].n_unique()
    per_month = df.group_by("block").len()
    counts = drawn.group_by("block").len().join(per_month, on="block", suffix="_once")
    assert (counts["len"] % counts["len_once"] == 0).all()


def test_effects_are_changes_from_an_index_of_zero():
    slope = {m: 0.1 * (i + 1) for i, m in enumerate(se.MODELS)}
    values = np.array(se.VALUES)
    spread = {k: 1 + 0.004 * (k - se.DRAWS / 2) * (k > 0) for k in range(se.DRAWS + 1)}  # draws around draw 0
    results = {(t, k): {m: 2.0 + s * spread[k] * values for m, s in slope.items()}
               for t in mc.TARGETS for k in range(se.DRAWS + 1)}
    out = se.effects(results)
    assert len(out) == len(mc.TARGETS) * len(se.MODELS) * len(se.VALUES)
    at_one = out.filter((pl.col("index") == 1) & (pl.col("target") == "MBTA total"))
    assert at_one["effect_pct"].to_list() == pytest.approx([100 * (np.exp(slope[m]) - 1) for m in at_one["model"]])
    stack = at_one.filter(pl.col("model") == sc.STACK).row(0, named=True)
    assert stack["effect_pct_low"] < stack["effect_pct"] < stack["effect_pct_high"]
    assert out.filter(pl.col("model") != sc.STACK)["effect_pct_low"].is_null().all()


def test_processed_effects():
    out = pl.read_csv(PROCESSED / "stack_effects.csv")
    assert len(out) == len(mc.TARGETS) * len(se.MODELS) * len(se.VALUES)
    assert (out.filter(pl.col("index") == 0)["effect_pct"] == 0).all()
    draws = pl.read_csv(PROCESSED / "stack_effects_draws.csv")
    assert len(draws) == len(mc.TARGETS) * se.DRAWS * len(se.VALUES)
    # The stack's interval is the middle 95% of its refits on drawn months.
    bounds = (draws.group_by("target", "index").agg(pl.col("effect_pct").quantile(0.025, "linear").alias("low"),
                                                   pl.col("effect_pct").quantile(0.975, "linear").alias("high"))
              .join(out.filter(pl.col("model") == sc.STACK), on=["target", "index"]))
    assert (bounds["low"] - bounds["effect_pct_low"]).abs().max() < 0.01
    assert (bounds["high"] - bounds["effect_pct_high"]).abs().max() < 0.01
