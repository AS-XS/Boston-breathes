"""Do the years before the pandemic narrow the shares of students away?

population_model.py fits the shares away on the subway in 2022-2025, the years the passenger survey pools, and
uses 2016-2019 only as a check. Its interval for the share away on breaks other than summer is wide. This check
fits the same model, the summer-and-breaks version with the Semester Pass measure, on both periods together: the
weekly slopes of each period are taken as population_model.py computes them (station-year and week levels
within the period), with a level for each period and each kind of day, and with the share away in summer and on
breaks the same in both. The slope per student (k) may differ between periods, since the survey's shares of
student riders are of 2022-2025; with one k the fit is nonlinear, so all fits here are by nonlinear least
squares, which for one period gives population_model.py's estimates.

Reported: the shares (and each period's k) fitted on 2022-2025 alone, 2016-2019 alone, both with a k for each
period, and both with one k, with 95% intervals from refitting on calendar months drawn with replacement (not
widened, unlike the estimate's band); and the difference between the two periods' shares, with its interval
from their independent refits. The 2026 test year is not used.

Outputs in data/processed/:
  * population_pooled_shares.csv  shares and k with 95% intervals for each fit, and the difference between the
                                  periods
"""

import numpy as np
import polars as pl
from scipy.optimize import least_squares

from boston_breathes import population_model as pm
from boston_breathes.paths import PROCESSED

PERIODS = ["2022-2025", "2016-2019"]
PARTS = ["summer", "breaks"]
DRAWS = 1000
FITS = {"2022-2025 alone": ([PERIODS[0]], True), "2016-2019 alone": ([PERIODS[1]], True),
        "both periods, a k for each": (PERIODS, True), "both periods, one k": (PERIODS, False)}


def arrays(df: pl.DataFrame) -> dict[str, np.ndarray]:
    cols = {c: df[c].to_numpy() for c in ["weekday", "weekend", "out_dev", "summer_dev", "breaks_dev"]}
    return cols | {"p": np.array([PERIODS.index(v) for v in df["period"]])}


def residuals(theta: np.ndarray, a: dict[str, np.ndarray], own_k: bool) -> np.ndarray:
    """theta: the summer and breaks shares, a k for each period, then each period's weekday and weekend
    levels. Weekday slope = level + k x share out of session; weekend slope = level + k x (summer share x summer
    out of session + breaks share x breaks out of session), all as deviations from the year's mean."""
    summer, breaks = theta[0], theta[1]
    k = theta[2:4][a["p"]] if own_k else np.full(len(a["p"]), theta[2])
    weekday_level, weekend_level = theta[4:6][a["p"]], theta[6:8][a["p"]]
    return np.r_[a["weekday"] - weekday_level - k * a["out_dev"],
                 a["weekend"] - weekend_level - k * (summer * a["summer_dev"] + breaks * a["breaks_dev"])]


def fit(df: pl.DataFrame, own_k: bool) -> np.ndarray:
    """Shares and k (the k of a period missing from df stays at its starting value and is not reported)."""
    start = np.r_[0.8, 0.8, -6.0, -6.0, 0.0, 0.0, 0.0, 0.0]
    return least_squares(residuals, start, args=(arrays(df), own_k)).x


def refits(df: pl.DataFrame, own_k: bool, rng: np.random.Generator, draws: int = DRAWS) -> np.ndarray:
    blocks = df["week_start"].dt.strftime("%Y-%m")
    by_block = {b: df.filter(blocks == b) for b in blocks.unique().sort()}
    names = list(by_block)
    return np.array([fit(pl.concat([by_block[names[i]] for i in rng.integers(0, len(names), len(names))]), own_k)
                     for _ in range(draws)])


def period_slopes(inputs: pl.DataFrame, by_station: pl.DataFrame, survey: pl.DataFrame) -> pl.DataFrame:
    """Weekly slopes with the deviation inputs, for both periods, as population_model.py computes them."""
    frames = []
    for period in PERIODS:
        sw = pm.station_weeks(by_station, survey, inputs, pm.PERIODS[period])
        frames.append(pm.deviations(pm.weekly_slopes(sw, pm.MAIN_MEASURE).join(inputs, on="week_start"))
                      .with_columns(pl.lit(period).alias("period")))
    return pl.concat(frames, how="diagonal_relaxed")


def build(slopes: pl.DataFrame, rng: np.random.Generator) -> pl.DataFrame:
    rows, draws_by = [], {}
    for name, (periods, own_k) in FITS.items():
        df = slopes.filter(pl.col("period").is_in(periods))
        theta, draws = fit(df, own_k), refits(df, own_k, rng)
        draws_by[name] = draws
        params = [*PARTS, *[f"k {p}" for p in periods]] if own_k else [*PARTS, "k"]
        index = {**{p: i for i, p in enumerate(PARTS)}, "k": 2,
                 **{f"k {p}": 2 + PERIODS.index(p) for p in PERIODS}}
        for param in params:
            low, high = np.percentile(draws[:, index[param]], [2.5, 97.5])
            rows.append({"fit": name, "parameter": param, "weeks": len(df), "estimate": float(theta[index[param]]),
                         "low": float(low), "high": float(high)})
    recent, early = draws_by["2022-2025 alone"], draws_by["2016-2019 alone"]
    point = {r["parameter"]: r["estimate"] for r in rows if r["fit"] in ("2022-2025 alone",)}
    point_early = {r["parameter"]: r["estimate"] for r in rows if r["fit"] == "2016-2019 alone"}
    for i, part in enumerate(PARTS):
        low, high = np.percentile(recent[:, i] - early[:, i], [2.5, 97.5])
        rows.append({"fit": "2022-2025 minus 2016-2019", "parameter": part, "weeks": None,
                     "estimate": point[part] - point_early[part], "low": float(low), "high": float(high)})
    return pl.DataFrame(rows)


def main() -> None:
    def read(name: str, **kw) -> pl.DataFrame:
        return pl.read_csv(PROCESSED / name, try_parse_dates=True, **kw)

    inputs = pm.weekly_inputs(read("students_away_weekly.csv"),
                              read("student_presence_weekly.csv", infer_schema_length=None))
    slopes = period_slopes(inputs, read("mbta_weekly_by_station.csv"), read("mbta_survey_by_station.csv"))
    out = build(slopes, np.random.default_rng(0)).with_columns(pl.col("estimate", "low", "high").round(4))
    out.write_csv(PROCESSED / "population_pooled_shares.csv")
    with pl.Config(tbl_rows=50, tbl_width_chars=160):
        print(out)


if __name__ == "__main__":
    main()
