"""What do station closures change in the subway travel models?

Stations close for track work, mostly on weekends and sometimes for weeks, with shuttle buses instead of gated
entries. mbta.py flags a station-day as closed when its entries are below half of its usual level for that kind of
day, after the whole system's change that day. The population model leaves out station-weeks with a closed day; the
travel models' subway targets add up every study-area station, so model_comparison.py gives them the share of
study-area station-days closed each week, each station weighted by its median weekly entries over the year before
(for the campus ratio, at campus stations and at stations away from campuses, its two halves), and every model
built on it takes them. This check refits model_comparison.py's three
families with the index, and model_search.py's stack of eleven with all its inputs, without the closures, on the
same held-out months.

The flag is read from the entries themselves, so it stands for a schedule of closures rather than being known in
advance. It is checked against the index: if student breaks set it off, it would take credit for the students.

Reported for each subway target: typical error without and with the closures, and the change with a 95% interval
from drawing calendar months with replacement (stack_checks.py's draws), over all weeks and by kind of week and
period; the index's effect in the linear families without and with them (Newey-West intervals); and the closures'
own effect.

The stack with the closures is read from stack_checks.py's held-out predictions, which make stack-checks writes
first.

Run time: about 50 minutes on 4 cores.

Outputs in data/processed/:
  * closures_accuracy.csv  typical error of each model without and with the closures, by kind of week and period,
                           and the change with its 95% interval
  * closures_effects.csv   the index's effect without and with the closures, and each closure input's effect for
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

TARGETS = ["MBTA campus ratio", "MBTA total"]
FAMILIES = [mc.SMOOTH, mc.WEEKS, mc.TREES]
STEP = 0.1  # closure effects are reported for 10 points more of the station-days closed


@functools.cache
def table(target: str, closures: bool = True) -> pl.DataFrame:
    """A subway target's weeks, with its closure inputs or without them."""
    df = mc.prepare(ms.weekly_table(), target)
    return df if closures else df.drop(mc.closures(df))


@functools.cache
def stack_designs(target: str) -> dict[str, np.ndarray]:
    df = table(target, closures=False)
    return ms.designs(df, sc.set_columns(df, sc.SETS[0]))


def stack_month(target: str, month: str) -> np.ndarray:
    """The stack of eleven's prediction for one held-out month, with all of the search's inputs but no closures."""
    warnings.filterwarnings("ignore", category=ConvergenceWarning)
    with threadpool_limits(limits=1):
        df = table(target, closures=False)
        pred, _ = ms.held_out_month(stack_designs(target), df["y"].to_numpy(), df["week_start"].to_numpy(),
                                    df["block"].to_numpy(), month)
    return pred[sc.STACK]


def predictions() -> pl.DataFrame:
    """Held-out predictions of each subway week by every model, without and with the closures."""
    tasks = [(target, month) for target in TARGETS for month in table(target)["block"].unique().sort()]
    # Spawned, not forked: a worker forked after this process has read tables can hang inside polars.
    with ProcessPoolExecutor(max_workers=os.cpu_count(), mp_context=multiprocessing.get_context("spawn")) as pool:
        stacked = dict(zip(tasks, pool.map(stack_month, *zip(*tasks))))
    checks = pl.read_csv(PROCESSED / "stack_checks_predictions.csv", try_parse_dates=True).filter(
        pl.col("inputs") == sc.SETS[0])
    frames = []
    for target in TARGETS:
        df = table(target)
        months = df["block"].to_numpy()
        pred = {}
        for family in FAMILIES:
            for label, d in (("without", table(target, closures=False)), ("with", df)):
                pred[(family, label)] = mc.held_out_predictions(d, mc.design(d, family, ["presence_index"]),
                                                                family)[0]
        without = np.empty(len(df))
        for month in np.unique(months):
            without[months == month] = stacked[(target, month)]
        pred[(sc.STACK, "without")] = without
        pred[(sc.STACK, "with")] = df.select("week_start").join(
            checks.filter(pl.col("target") == target), on="week_start", how="left")[sc.STACK].to_numpy()
        frames += [df.select("week_start", "block", "presence_index", "y", *mc.closures(df)).with_columns(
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
    """The index's effect, without and with the closures, and the closures' own, in the linear families."""
    pct = lambda b: 100 * (math.exp(b) - 1)
    rows = []
    for target in TARGETS:
        for family in (mc.SMOOTH, mc.WEEKS):
            for label, d in (("without", table(target, closures=False)), ("with", table(target))):
                y = d["y"].to_numpy()
                x = mc.design(d, family, ["presence_index"])
                beta = np.linalg.lstsq(x, y, rcond=None)[0]
                se = mc.newey_west(x, y - x @ beta)
                names = [*mc.features(d, family), "presence_index"]
                for name in ["presence_index", *mc.closures(d)]:
                    b, s = beta[names.index(name)], se[names.index(name)]
                    scale = 1 if name == "presence_index" else STEP
                    rows.append({"target": target, "family": family, "closures": label, "input": name,
                                 "effect_pct": pct(scale * b), "effect_pct_low": pct(scale * (b - 1.96 * s)),
                                 "effect_pct_high": pct(scale * (b + 1.96 * s))})
    return pl.DataFrame(rows)


def main() -> None:
    acc = accuracy(predictions()).with_columns(pl.selectors.float().round(4))
    acc.write_csv(PROCESSED / "closures_accuracy.csv")
    eff = effects().with_columns(pl.selectors.float().round(3))
    eff.write_csv(PROCESSED / "closures_effects.csv")
    with pl.Config(tbl_rows=100, tbl_cols=-1, tbl_width_chars=200):
        print(acc.filter(pl.col("kind_of_week") == "all weeks"))
        print(eff)


if __name__ == "__main__":
    main()
