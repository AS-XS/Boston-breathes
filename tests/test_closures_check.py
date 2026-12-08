import numpy as np

from boston_breathes import closures_check as cc
from boston_breathes import model_comparison as mc
from boston_breathes import model_search as ms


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

