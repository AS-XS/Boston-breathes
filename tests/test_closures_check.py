import numpy as np

from boston_breathes import closures_check as cc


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

