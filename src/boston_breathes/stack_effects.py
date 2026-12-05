"""How large an effect of the student calendars does the best travel model imply?

The stack of all eleven models of model_search.py, with the Student Presence Index as its only input from the
student calendars (stack_checks.py's "the index and the weather detail"), is fitted on every week of each travel
target. Every week is then predicted again with the index set to 0, 0.25, 0.5, 0.75 and 1 and everything else as
observed; the change in the mean prediction from an index of 0 is the effect the model implies (its partial
dependence on the index), comparable with the index's coefficient in model_comparison.py's linear models, which is
the same quantity for a linear model. Each model of the stack is reported too.

An index of 1 in August, or of 0 in October, is never observed, so the flexible models must extrapolate there; where
the models of the stack disagree, the data do not pin the effect down.

Interval: the stack refitted on calendar months drawn with replacement (100 draws), the same draws for every target.

Run time: about 1 hour on 4 cores.

Outputs in data/processed/:
  * stack_effects.csv        for each target, model and value of the index, the implied change in weekly travel
                             against an index of 0 (%), and for the stack its 95% interval
  * stack_effects_draws.csv  the stack's implied change in each of the refits on drawn months
"""

import functools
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

VALUES = [0.0, 0.25, 0.5, 0.75, 1.0]
DRAWS = 100
MODELS = [*ms.SINGLES, *ms.COMBINED]


@functools.cache
def table(target: str) -> pl.DataFrame:
    return mc.prepare(ms.weekly_table(), target)


def resample(df: pl.DataFrame, draw: int) -> pl.DataFrame:
    """The weeks of calendar months drawn with replacement (draw 0: every week once)."""
    if draw == 0:
        return df
    months = df["block"].unique().sort()
    drawn = months.gather(np.random.default_rng(draw).integers(0, len(months), len(months)))
    return pl.DataFrame({"block": drawn}).join(df, on="block", how="left", maintain_order="left").select(df.columns)


def mean_predictions(target: str, draw: int) -> dict[str, np.ndarray]:
    """Each model's mean prediction over every week at each value of the index, fitted on one draw of months."""
    warnings.filterwarnings("ignore", category=ConvergenceWarning)
    with threadpool_limits(limits=1):
        df = table(target)
        fit = resample(df, draw)
        counterfactual = pl.concat([df.with_columns(pl.lit(v).alias("presence_index")) for v in VALUES])
        both = pl.concat([fit, counterfactual], how="vertical_relaxed")
        d = ms.designs(both, sc.set_columns(both, sc.SETS[1]))
        y, months = both["y"].to_numpy(), both["block"].to_numpy()
        train = np.arange(len(both)) < len(fit)
        pred, oof = ms.target_members(d, y, months, train, ~train)
        combined, _ = ms.combine(pred, oof, y[train])
    return {name: v.reshape(len(VALUES), len(df)).mean(axis=1) for name, v in {**pred, **combined}.items()}


def draw_effects(results: dict[tuple[str, int], dict[str, np.ndarray]], target: str) -> np.ndarray:
    """The stack's implied change against an index of 0 (%) in each refit on drawn months, by value of the index."""
    draws = np.stack([results[(target, k)][sc.STACK] for k in range(1, DRAWS + 1)])
    return 100 * (np.exp(draws - draws[:, :1]) - 1)


def effects(results: dict[tuple[str, int], dict[str, np.ndarray]]) -> pl.DataFrame:
    rows = []
    for target in mc.TARGETS:
        low, high = np.percentile(draw_effects(results, target), [2.5, 97.5], axis=0)
        for model in MODELS:
            mean = results[(target, 0)][model]
            for j, value in enumerate(VALUES):
                rows.append({"target": target, "model": model, "index": value,
                             "effect_pct": 100 * (np.exp(mean[j] - mean[0]) - 1),
                             "effect_pct_low": low[j] if model == sc.STACK else None,
                             "effect_pct_high": high[j] if model == sc.STACK else None})
    return pl.DataFrame(rows)


def main() -> None:
    tasks = [(target, k) for k in range(DRAWS + 1) for target in mc.TARGETS]
    # Spawned, not forked: a worker forked after this process has read tables can hang inside polars.
    with ProcessPoolExecutor(max_workers=os.cpu_count(), mp_context=multiprocessing.get_context("spawn")) as pool:
        results = dict(zip(tasks, pool.map(mean_predictions, *zip(*tasks))))
    out = effects(results).with_columns(pl.selectors.float().round(3))
    out.write_csv(PROCESSED / "stack_effects.csv")
    pl.DataFrame([{"target": target, "draw": k + 1, "index": value, "effect_pct": round(float(e), 3)}
                  for target in mc.TARGETS for k, row in enumerate(draw_effects(results, target))
                  for value, e in zip(VALUES, row)]).write_csv(PROCESSED / "stack_effects_draws.csv")
    with pl.Config(tbl_rows=100, tbl_cols=-1, tbl_width_chars=200):
        print(out.filter(pl.col("index") == 1).sort("target", "effect_pct"))


if __name__ == "__main__":
    main()
