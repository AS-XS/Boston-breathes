import numpy as np
import polars as pl

from boston_breathes import closures_check as cc
from boston_breathes import stack_checks as sc
from boston_breathes.paths import PROCESSED


def test_weekly_shares_are_shares_of_station_days():
    w = cc.weekly_shares()
    assert w["week_start"].is_unique().all()
    shares = w.select("closed_share", "closed_campus", "closed_away").to_numpy()
    assert ((shares >= 0) & (shares <= 1)).all()


def test_every_subway_week_has_closures_unrelated_to_the_index():
    for target in cc.INPUTS:
        df = cc.table(target)
        assert df["closed_share"].null_count() == 0
        for c in cc.INPUTS[target]:
            assert abs(np.corrcoef(df["presence_index"], df[c])[0, 1]) < 0.1


def test_processed_closures_check():
    acc = pl.read_csv(PROCESSED / "closures_accuracy.csv")
    models = len(cc.FAMILIES) + 1
    assert len(acc) == len(cc.INPUTS) * models * 6
    # Without the closures, the stack is stack_checks.py's, so its error is the one reported there.
    checks = pl.read_csv(PROCESSED / "stack_checks_accuracy.csv").filter(
        (pl.col("model") == sc.STACK) & (pl.col("inputs") == sc.SETS[0]))
    joined = acc.filter(pl.col("model") == sc.STACK).join(checks, on=["target", "kind_of_week"])
    assert len(joined) == len(cc.INPUTS) * 6
    assert (joined["typical_error_without_pct"] - joined["typical_error_pct"]).abs().max() < 0.01
    eff = pl.read_csv(PROCESSED / "closures_effects.csv")
    assert len(eff) == sum(2 * (1 + (1 + len(c))) for c in cc.INPUTS.values())
    assert (eff["effect_pct_low"] <= eff["effect_pct"]).all() and (eff["effect_pct"] <= eff["effect_pct_high"]).all()
