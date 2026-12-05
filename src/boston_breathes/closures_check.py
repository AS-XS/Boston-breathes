"""Do station closures explain the subway's misses, and do they change what the travel models say about students?

Stations close for track work, mostly on weekends and sometimes for weeks, with shuttle buses instead of gated
entries. mbta.py flags a station-day as closed when its entries are below half of its usual level for that kind of
day, after the whole system's change that day; the population model leaves out station-weeks with a closed day, but
the travel models' subway targets add up every study-area station and have no input for closures. Here, the share
of study-area station-days closed each week (for the campus ratio, at campus stations and at stations away from
campuses, its two halves) is added to model_comparison.py's three families with the index and to model_search.py's stack of eleven with all its
inputs, on the same held-out months.

The flag is read from the entries themselves, so it is not an input known in advance; it measures how much of the
network was shut, which planned closures would also give. It is checked against the index: if student breaks set it
off, it would take credit for the students.

Reported for each subway target: typical error with and without the closures, and the change with a 95% interval
from drawing calendar months with replacement (stack_checks.py's draws), over all weeks and by kind of week and
period; the index's effect in the linear families with and without them (Newey-West intervals); and the closures'
own effect.

The stack without the closures is read from stack_checks.py's held-out predictions, which make stack-checks writes
first.

Run time: about 50 minutes on 4 cores.

Outputs in data/processed/:
  * closures_weekly.csv    each week's share of study-area station-days closed, in all, at campus stations and
                           at stations away from campuses
  * closures_accuracy.csv  typical error of each model with and without the closures, by kind of week and period,
                           and the change with its 95% interval
  * closures_effects.csv   the index's effect with and without the closures, and each closure input's effect for
                           10 points more of the station-days closed, in the linear families
"""

import functools
import math
import multiprocessing
import os
import warnings
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import polars as pl
from sklearn.exceptions import ConvergenceWarning
from threadpoolctl import threadpool_limits

from boston_breathes import model_comparison as mc
from boston_breathes import model_search as ms
from boston_breathes import stack_checks as sc
from boston_breathes.paths import PROCESSED

INPUTS = {"MBTA campus ratio": ["closed_campus", "closed_away"], "MBTA total": ["closed_share"]}
FAMILIES = [mc.SMOOTH, mc.WEEKS, mc.TREES]
STEP = 0.1  # closure effects are reported for 10 points more of the station-days closed


def weekly_shares() -> pl.DataFrame:
    """Share of study-area station-days closed each week, in all (near-campus stations included), at campus stations
    and at stations away from campuses."""
    stations = pl.read_csv(PROCESSED / "mbta_stations.csv").filter(pl.col("in_study_area"))
    weekly = pl.read_csv(PROCESSED / "mbta_weekly_by_station.csv", try_parse_dates=True).join(
        stations.select("stop_id", "campus_zone"), on="stop_id")
    zone = lambda z: (pl.col("closed_days").filter(pl.col("campus_zone") == z).sum()
                      / (7 * (pl.col("campus_zone") == z).sum()))
    return (weekly.group_by("week_start")
            .agg((pl.col("closed_days").sum() / (7 * pl.len())).alias("closed_share"),
                 zone("campus").alias("closed_campus"), zone("away").alias("closed_away"))
            .sort("week_start"))


@functools.cache
def table(target: str) -> pl.DataFrame:
    df = mc.prepare(ms.weekly_table(), target).join(weekly_shares(), on="week_start", how="left")
    assert df["closed_share"].null_count() == 0, "a modelled week has no station rows"
    return df


@functools.cache
def stack_designs(target: str) -> dict[str, np.ndarray]:
    df = table(target)
    return ms.designs(df, [*sc.set_columns(df, sc.SETS[0]), *INPUTS[target]])


def stack_month(target: str, month: str) -> np.ndarray:
    """The stack of eleven's prediction for one held-out month, with all of the search's inputs and the closures."""
    warnings.filterwarnings("ignore", category=ConvergenceWarning)
    with threadpool_limits(limits=1):
        df = table(target)
        pred, _ = ms.held_out_month(stack_designs(target), df["y"].to_numpy(), df["week_start"].to_numpy(),
                                    df["block"].to_numpy(), month)
    return pred[sc.STACK]


def predictions() -> pl.DataFrame:
    """Held-out predictions of each subway week by every model, with and without the closures."""
    tasks = [(target, month) for target in INPUTS for month in table(target)["block"].unique().sort()]
    # Spawned, not forked: a worker forked after this process has read tables can hang inside polars.
    with ProcessPoolExecutor(max_workers=os.cpu_count(), mp_context=multiprocessing.get_context("spawn")) as pool:
        stacked = dict(zip(tasks, pool.map(stack_month, *zip(*tasks))))
    checks = pl.read_csv(PROCESSED / "stack_checks_predictions.csv", try_parse_dates=True).filter(
        pl.col("inputs") == sc.SETS[0])
    frames = []
    for target, closures in INPUTS.items():
        df = table(target)
        months = df["block"].to_numpy()
        pred = {}
        for family in FAMILIES:
            for label, extra in (("without", []), ("with", closures)):
                x = mc.design(df, family, ["presence_index", *extra])
                pred[(family, label)] = mc.held_out_predictions(df, x, family)[0]
        before = df.select("week_start").join(checks.filter(pl.col("target") == target), on="week_start", how="left")
        pred[(sc.STACK, "without")] = before[sc.STACK].to_numpy()
        with_closures = np.empty(len(df))
        for month in np.unique(months):
            with_closures[months == month] = stacked[(target, month)]
        pred[(sc.STACK, "with")] = with_closures
        frames += [df.select("week_start", "block", "presence_index", "y", *closures).with_columns(
            pl.lit(target).alias("target"), pl.lit(model).alias("model"), pl.lit(label).alias("closures"),
            pl.Series("prediction", v)) for (model, label), v in pred.items()]
    return pl.concat(frames, how="diagonal")


def accuracy(pred: pl.DataFrame) -> pl.DataFrame:
    rows = []
    for (target, model), d in pred.group_by("target", "model", maintain_order=True):
        without, with_ = (d.filter(pl.col("closures") == c) for c in ("without", "with"))
        y = without["y"].to_numpy()
        counts, which = sc.month_draws(without["block"].to_numpy())
        se = {c: (y - f["prediction"].to_numpy()) ** 2 for c, f in (("without", without), ("with", with_))}
        for kind, mask in sc.kinds_of_week(without).items():
            r = np.flatnonzero(mask)
            ratio, low, high = sc.rmse_ratio(se["with"], se["without"], r, counts, which)
            rows.append({"target": target, "model": model, "kind_of_week": kind, "weeks": len(r),
                         **{f"typical_error_{c}_pct": 100 * (math.exp(math.sqrt(se[c][r].mean())) - 1) for c in se},
                         "change_pct": 100 * (ratio - 1), "change_pct_low": 100 * (low - 1),
                         "change_pct_high": 100 * (high - 1)})
    return pl.DataFrame(rows)


def effects() -> pl.DataFrame:
    """The index's effect, with and without the closures, and the closures' own, in the linear families."""
    pct = lambda b: 100 * (math.exp(b) - 1)
    rows = []
    for target, closures in INPUTS.items():
        df = table(target)
        y = df["y"].to_numpy()
        for family in (mc.SMOOTH, mc.WEEKS):
            for label, extra in (("without", []), ("with", closures)):
                x = mc.design(df, family, ["presence_index", *extra])
                beta = np.linalg.lstsq(x, y, rcond=None)[0]
                se = mc.newey_west(x, y - x @ beta)
                first = len(mc.FEATURES[family])
                for j, name in enumerate(["presence_index", *extra]):
                    b, s = beta[first + j], se[first + j]
                    scale = 1 if name == "presence_index" else STEP
                    rows.append({"target": target, "family": family, "closures": label, "input": name,
                                 "effect_pct": pct(scale * b), "effect_pct_low": pct(scale * (b - 1.96 * s)),
                                 "effect_pct_high": pct(scale * (b + 1.96 * s))})
    return pl.DataFrame(rows)


def main() -> None:
    weekly_shares().with_columns(pl.selectors.float().round(4)).write_csv(PROCESSED / "closures_weekly.csv")
    acc = accuracy(predictions()).with_columns(pl.selectors.float().round(4))
    acc.write_csv(PROCESSED / "closures_accuracy.csv")
    eff = effects().with_columns(pl.selectors.float().round(3))
    eff.write_csv(PROCESSED / "closures_effects.csv")
    with pl.Config(tbl_rows=100, tbl_cols=-1, tbl_width_chars=200):
        print(acc.filter(pl.col("kind_of_week") == "all weeks"))
        print(eff)


if __name__ == "__main__":
    main()
