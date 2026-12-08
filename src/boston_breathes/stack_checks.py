"""Checks on the best travel model of model_search.py: do the student calendars still matter in it, where do its
errors fall, and how wide must honest intervals be?

The best model of model_search.py for weekly travel, the stack of all eleven models, is refitted for each held-out
month as there (each calendar month predicted from the other weeks, without the week on either side), with three
sets of inputs added to weather, holidays, network size, closures (for the subway) and the season (a level for each
week of the year, or the day of the year):
  * all: the Student Presence Index, the student detail (the summer-break share, the housing presence index, the
    shares out of session at Thanksgiving, in winter and in spring, the change in the index from the week before
    and to the week after, and the ten largest universities' calendars) and the weather detail (maximum and minimum
    temperature, total rain and snow, last week's mean temperature, rain days and snow days): model_search.py's
    "more inputs";
  * the index and the weather detail, without the student detail;
  * the weather detail alone, without any input from the student calendars. The season stays, so this asks what
    the calendars add beyond the average year.

Each week's error is broken down by kind of week (fully in session, partly, out of session) and by period (before
and after the COVID-19 pandemic, whose weeks are left out), against the better of model_comparison.py's linear model
and trees with the index (the reference), with 95% intervals from drawing calendar months with replacement (the same
draws for every comparison). Intervals for the predictions are formed from the other months' held-out errors (the
quantile of their absolute size, without the held-out month and the week on either side), pooled or from only the
weeks of the same kind, of the same period, or both, and scored by how often they contain the week's travel. The
groupings by period were added after a first run showed the pooled intervals too narrow after the pandemic for the
subway.

Run time: about 4 hours on 4 cores.

Outputs in data/processed/:
  * stack_checks_predictions.csv  held-out prediction of every week by every model and set of inputs, and by the
                                  reference
  * stack_checks_accuracy.csv     typical error by model, set of inputs and kind of week or period, its change
                                  against the reference and, without some inputs, against all of them, each with a
                                  95% interval
  * stack_checks_intervals.csv    coverage and half-width of 80% and 95% intervals for the stack and the reference,
                                  by kind of week and period
"""

import functools
import multiprocessing
import os
import warnings
from concurrent.futures import ProcessPoolExecutor
from datetime import date

import numpy as np
import polars as pl
from sklearn.exceptions import ConvergenceWarning
from threadpoolctl import threadpool_limits

from boston_breathes import model_comparison as mc
from boston_breathes import model_search as ms
from boston_breathes.paths import PROCESSED

SETS = ["all", "the index and the weather detail", "the weather detail alone"]
STUDENT_DETAIL = ["summer_break_share", "housing_presence_index", "thanksgiving_share", "winter_share",
                  "spring_share", "index_change", "index_next_change"]
WEATHER_DETAIL = [c for c in ms.EXTRA if c not in STUDENT_DETAIL]
MODELS = [*ms.SINGLES, *ms.COMBINED]
STACK = "stacked, all"
REFERENCE = "reference"
OUT_OF_SESSION = 0.1  # weeks at or below this index are "out of session"
PANDEMIC = date(2020, 3, 1)
BOOTSTRAP = 2000
LEVELS = [0.8, 0.95]


def set_columns(df: pl.DataFrame, inputs: str) -> list[str]:
    """The inputs a set adds to model_comparison.py's weather, holidays, network size and closures."""
    return {SETS[0]: ms.input_columns(df, ms.INPUTS[1]), SETS[1]: ["presence_index", *WEATHER_DETAIL],
            SETS[2]: WEATHER_DETAIL}[inputs]


@functools.cache
def prepared(target: str, inputs: str) -> tuple[pl.DataFrame, dict[str, np.ndarray]]:
    df = mc.prepare(ms.weekly_table(), target)
    return df, ms.designs(df, set_columns(df, inputs))


def month_predictions(target: str, inputs: str, month: str) -> dict[str, np.ndarray]:
    """Every model's predictions for one held-out month, with one set of inputs."""
    warnings.filterwarnings("ignore", category=ConvergenceWarning)
    with threadpool_limits(limits=1):
        df, d = prepared(target, inputs)
        pred, _ = ms.held_out_month(d, df["y"].to_numpy(), df["week_start"].to_numpy(), df["block"].to_numpy(),
                                    month)
    return pred


def reference(df: pl.DataFrame) -> tuple[str, np.ndarray]:
    """The better of model_comparison.py's linear model and trees with the index, and its held-out predictions."""
    y = df["y"].to_numpy()
    pred = {f: mc.held_out_predictions(df, mc.design(df, f, ["presence_index"]), f)[0] for f in (mc.WEEKS, mc.TREES)}
    best = min(pred, key=lambda f: ((y - pred[f]) ** 2).mean())
    return best, pred[best]


def predictions() -> pl.DataFrame:
    """Held-out predictions of every week, for every target, set of inputs and model, and the reference."""
    tables = {target: mc.prepare(ms.weekly_table(), target) for target in mc.TARGETS}
    tasks = [(target, inputs, month) for target, df in tables.items() for inputs in SETS
             for month in df["block"].unique().sort()]
    # Spawned, not forked: a worker forked after this process has read tables can hang inside polars.
    with ProcessPoolExecutor(max_workers=os.cpu_count(), mp_context=multiprocessing.get_context("spawn")) as pool:
        results = dict(zip(tasks, pool.map(month_predictions, *zip(*tasks))))
    frames = []
    for target, df in tables.items():
        months = df["block"].to_numpy()
        name, ref = reference(df)
        for inputs in SETS:
            pred = {n: np.empty(len(df)) for n in MODELS}
            for month in np.unique(months):
                for n, v in results[(target, inputs, month)].items():
                    pred[n][months == month] = v
            frames.append(df.select("week_start", "block", "presence_index", "y").with_columns(
                pl.lit(target).alias("target"), pl.lit(inputs).alias("inputs"), pl.lit(name).alias("reference_model"),
                pl.Series(REFERENCE, ref), *[pl.Series(n, v) for n, v in pred.items()]))
    return pl.concat(frames)


def kinds_of_week(df: pl.DataFrame) -> dict[str, np.ndarray]:
    index = df["presence_index"].to_numpy()
    before = (df["week_start"] < PANDEMIC).to_numpy()
    return {"all weeks": np.ones(len(df), dtype=bool), "fully in session": index >= mc.IN_SESSION,
            "partly in session": (index > OUT_OF_SESSION) & (index < mc.IN_SESSION),
            "out of session": index <= OUT_OF_SESSION, "before the pandemic": before, "after the pandemic": ~before}


def month_draws(months: np.ndarray, draws: int = BOOTSTRAP, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """How often each calendar month is drawn in each resample of months, and each week's month."""
    unique, which = np.unique(months, return_inverse=True)
    rng = np.random.default_rng(seed)
    counts = np.stack([np.bincount(rng.integers(0, len(unique), len(unique)), minlength=len(unique))
                       for _ in range(draws)])
    return counts, which


def rmse_ratio(se: np.ndarray, se_base: np.ndarray, rows: np.ndarray, counts: np.ndarray,
               which: np.ndarray) -> tuple[float, float, float]:
    """RMSE over `rows` divided by the base's, and its 95% interval over the resamples of months."""
    by_month = np.bincount(which[rows], weights=se[rows], minlength=counts.shape[1])
    base = np.bincount(which[rows], weights=se_base[rows], minlength=counts.shape[1])
    low, high = np.percentile(np.sqrt((counts @ by_month) / (counts @ base)), [2.5, 97.5])
    return float(np.sqrt(se[rows].mean() / se_base[rows].mean())), float(low), float(high)


def accuracy(pred: pl.DataFrame) -> pl.DataFrame:
    """Typical error of every model, set of inputs and kind of week, against the reference and against all the
    inputs."""
    rows = []
    for target in pred["target"].unique(maintain_order=True):
        by_set = {i: pred.filter((pl.col("target") == target) & (pl.col("inputs") == i)) for i in SETS}
        first = by_set[SETS[0]]
        y = first["y"].to_numpy()
        counts, which = month_draws(first["block"].to_numpy())
        se_ref = (y - first[REFERENCE].to_numpy()) ** 2
        for kind, mask in kinds_of_week(first).items():
            r = np.flatnonzero(mask)
            entries = [(REFERENCE, None, se_ref)] + [(m, i, (y - by_set[i][m].to_numpy()) ** 2)
                                                      for i in SETS for m in MODELS]
            for model, inputs, se in entries:
                ratio, low, high = rmse_ratio(se, se_ref, r, counts, which)
                row = {"target": target, "model": model, "inputs": inputs, "kind_of_week": kind, "weeks": len(r),
                       "reference_model": first["reference_model"][0], "rmse": float(np.sqrt(se[r].mean())),
                       "typical_error_pct": 100 * (np.exp(np.sqrt(se[r].mean())) - 1),
                       "change_pct": 100 * (ratio - 1), "change_pct_low": 100 * (low - 1),
                       "change_pct_high": 100 * (high - 1)}
                if inputs not in (None, SETS[0]):
                    se_all = (y - by_set[SETS[0]][model].to_numpy()) ** 2
                    ratio, low, high = rmse_ratio(se, se_all, r, counts, which)
                    row |= {"change_against_all_pct": 100 * (ratio - 1), "change_against_all_pct_low": 100 * (low - 1),
                            "change_against_all_pct_high": 100 * (high - 1)}
                rows.append(row)
    return pl.DataFrame(rows, infer_schema_length=None)


def interval_half_widths(residual: np.ndarray, weeks: np.ndarray, months: np.ndarray, groups: np.ndarray,
                         level: float) -> np.ndarray:
    """For each week, the `level` quantile of the absolute held-out errors of the other months' weeks of its group,
    without its own month and the week on either side (with the finite-sample correction of split conformal
    prediction)."""
    buffer = np.timedelta64(7 * mc.BUFFER_WEEKS, "D")
    out = np.empty(len(residual))
    for month in np.unique(months):
        test = months == month
        near = (weeks >= weeks[test].min() - buffer) & (weeks <= weeks[test].max() + buffer)
        for g in np.unique(groups[test]):
            others = np.abs(residual[~near & (groups == g)])
            q = min(1.0, level * (1 + 1 / len(others)))
            out[test & (groups == g)] = np.quantile(others, q, method="higher")
    return out


def intervals(pred: pl.DataFrame) -> pl.DataFrame:
    """Coverage and half-width of intervals for the stack with all inputs and for the reference."""
    rows = []
    for target in pred["target"].unique(maintain_order=True):
        df = pred.filter((pl.col("target") == target) & (pl.col("inputs") == SETS[0]))
        kinds = kinds_of_week(df)
        session = np.select([kinds["fully in session"], kinds["partly in session"]], [0, 1], 2)
        period = kinds["after the pandemic"].astype(int)
        methods = {"pooled": np.zeros(len(df), dtype=int), "by kind of week": session, "by period": period,
                   "by kind of week and period": 2 * session + period}
        y, weeks, months = df["y"].to_numpy(), df["week_start"].to_numpy(), df["block"].to_numpy()
        for model in (STACK, REFERENCE):
            residual = y - df[model].to_numpy()
            for method, groups in methods.items():
                for level in LEVELS:
                    half = interval_half_widths(residual, weeks, months, groups, level)
                    inside = np.abs(residual) <= half
                    for kind, mask in kinds.items():
                        rows.append({"target": target, "model": model, "method": method, "level": level,
                                     "kind_of_week": kind, "weeks": int(mask.sum()),
                                     "coverage": float(inside[mask].mean()),
                                     "half_width_pct": float(100 * (np.exp(half[mask]) - 1).mean())})
    return pl.DataFrame(rows)


def main() -> None:
    pred = predictions()
    pred.with_columns(pl.selectors.float().round(5)).write_csv(PROCESSED / "stack_checks_predictions.csv")
    acc = accuracy(pred).with_columns(pl.selectors.float().round(4))
    acc.write_csv(PROCESSED / "stack_checks_accuracy.csv")
    ints = intervals(pred).with_columns(pl.selectors.float().round(4))
    ints.write_csv(PROCESSED / "stack_checks_intervals.csv")
    with pl.Config(tbl_rows=200, tbl_cols=-1, tbl_width_chars=250, fmt_str_lengths=40):
        print(acc.filter(pl.col("model").is_in([STACK, REFERENCE]))
              .select("target", "inputs", "kind_of_week", pl.selectors.matches("typical|change").round(1)))
        print(ints.filter(pl.col("kind_of_week") == "all weeks"))


if __name__ == "__main__":
    main()
