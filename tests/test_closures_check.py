import numpy as np
import polars as pl

from boston_breathes import closures_check as cc
from boston_breathes import model_comparison as mc
from boston_breathes import model_search as ms
from boston_breathes import stack_checks as sc
from boston_breathes.paths import PROCESSED


def test_only_the_subway_targets_take_closures_and_they_can_be_dropped():
    for target in mc.TARGETS:
        df = mc.prepare(ms.weekly_table(), target)
        assert bool(mc.closures(df)) == target.startswith("MBTA")
    for target in cc.TARGETS:
        with_, without = cc.table(target), cc.table(target, closures=False)
        assert mc.closures(without) == []
        for family in cc.FAMILIES:
            widths = [mc.design(d, family, ["presence_index"]).shape[1] for d in (with_, without)]
            assert widths[0] - widths[1] == len(mc.closures(with_))


def test_closures_are_shares_unrelated_to_the_index():
    for target in cc.TARGETS:
        df = cc.table(target)
        for c in mc.closures(df):
            assert df[c].null_count() == 0 and df[c].is_between(0, 1).all()
            assert abs(np.corrcoef(df["presence_index"], df[c])[0, 1]) < 0.1



def test_processed_closures_check():
    acc = pl.read_csv(PROCESSED / "closures_accuracy.csv")
    assert len(acc) == len(cc.TARGETS) * (len(cc.FAMILIES) + 1) * 6
    checks = pl.read_csv(PROCESSED / "stack_checks_accuracy.csv").filter(
        (pl.col("model") == sc.STACK) & (pl.col("inputs") == sc.SETS[0]))
    joined = acc.filter(pl.col("model") == sc.STACK).join(checks, on=["target", "kind_of_week"])
    assert len(joined) == len(cc.TARGETS) * 6
    assert (joined["typical_error_with_pct"] - joined["typical_error_pct"]).abs().max() < 0.01
    eff = pl.read_csv(PROCESSED / "closures_effects.csv")
    closures = {t: mc.closures(cc.table(t)) for t in cc.TARGETS}
    assert len(eff) == sum(2 * (1 + 1 + len(c)) for c in closures.values())
    assert (eff["effect_pct_low"] <= eff["effect_pct"]).all() and (eff["effect_pct"] <= eff["effect_pct_high"]).all()
