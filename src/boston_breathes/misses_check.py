"""What else could explain the travel models' largest misses?

The best model's held-out errors (stack_checks.py) are not spread evenly over the weeks: much of each target's
squared error is a whole held-out month off, and errors in consecutive weeks are correlated. Its largest misses
are a few episodes, among them the subway in January 2022, when the Omicron wave peaked, and Bluebikes in
February 2015, Boston's snowiest month on record. This check adds three kinds of input, each fixed before it was
run, to the comparison's three families with the index, on the same held-out months:

  * a trend within the year: a piecewise-linear function of time that bends every 13, 26 or 52 weeks, so that a
    held-out month's level can follow its neighbours rather than its calendar year's (for gradient boosting, the
    time itself);
  * snow on the ground: the week's mean snow depth at Blue Hill Observatory in Milton, 15 km south of downtown
    (NOAA GHCN-Daily USC00190736; Logan does not report it), or the days with at least 2.5 cm (1 inch);
  * COVID-19: confirmed COVID-19 hospital admissions in Massachusetts each week, in thousands (CDC, NHSN Weekly
    Hospital Respiratory Data, from August 2020; 0 before the pandemic). From May to October 2024 reporting was
    voluntary and few hospitals reported; weeks with under three-quarters of the usual number of hospitals are
    interpolated.

Reported for each: typical error without and with it, and the change in RMSE with a 95% interval from resampling
calendar months (stack_checks.py's draws), over all weeks, with the typical error in winter 2015 (January to
March) and in January 2022. For the stack, the structure of its errors: the correlation of consecutive weeks'
errors, the share of its squared error that is each held-out month's mean error, and the months with the most.

Needs stack_checks.py's held-out predictions, the NOAA API and data.cdc.gov.

Run time: about 10 minutes on 4 cores.

Outputs in data/processed/:
  * misses_inputs_weekly.csv  the snow and COVID-19 inputs, one row per week
  * misses_structure.csv      the stack's error structure by target, and its five months with the most error
  * misses_check.csv          typical error without and with each input, by target and family
"""

import io
import math

import numpy as np
import polars as pl

from boston_breathes import http
from boston_breathes import model_comparison as mc
from boston_breathes import model_search as ms
from boston_breathes import stack_checks as sc
from boston_breathes.paths import PROCESSED, STUDY_END, STUDY_START
from boston_breathes.weeks import build_weeks

NOAA_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
SNOW_STATION = "USC00190736"  # Blue Hill Observatory, Milton MA
SNOW_COVER_MM = 25.0  # 1 inch on the ground
CDC_URL = "https://data.cdc.gov/resource/ua7e-t2fy.csv"  # NHSN Weekly Hospital Respiratory Data, by jurisdiction
MIN_REPORTING = 0.75  # weeks with fewer hospitals reporting than this share of the median are interpolated
TREND_WEEKS = [52, 26, 13]
SNOW = ["snow_depth_cm", "snow_cover_days"]
COVID = "covid_admissions_k"
FAMILIES = [mc.SMOOTH, mc.WEEKS, mc.TREES]
EPISODES = {"winter 2015": ("2015-01", "2015-03"), "January 2022": ("2022-01", "2022-01")}
TOP_MONTHS = 5


def download_snow() -> str:
    params = {"dataset": "daily-summaries", "stations": SNOW_STATION, "startDate": STUDY_START.isoformat(),
              "endDate": STUDY_END.isoformat(), "dataTypes": "SNWD", "units": "metric", "format": "csv",
              "includeAttributes": "false"}
    resp = http.get(NOAA_URL, params=params, timeout=120)
    resp.raise_for_status()
    return http.require(resp.content, NOAA_URL, b'"STATION"', "CSV").decode()


def weekly_snow(csv_text: str) -> pl.DataFrame:
    """Mean snow depth (cm) and days with at least SNOW_COVER_MM on the ground, per Monday-to-Sunday week."""
    daily = pl.read_csv(io.StringIO(csv_text), infer_schema=False).select(
        pl.col("DATE").str.to_date("%Y-%m-%d").alias("date"),
        pl.col("SNWD").str.strip_chars().cast(pl.Float64, strict=False).alias("snwd_mm"))
    return (daily.drop_nulls("snwd_mm")
            .with_columns((pl.col("date") - pl.duration(days=pl.col("date").dt.weekday() - 1)).alias("week_start"))
            .group_by("week_start")
            .agg((pl.col("snwd_mm").mean() / 10).round(2).alias("snow_depth_cm"),
                 (pl.col("snwd_mm") >= SNOW_COVER_MM).sum().cast(pl.Int64).alias("snow_cover_days"),
                 pl.len().alias("snow_days_reported"))
            .sort("week_start"))


def download_covid() -> str:
    params = {"jurisdiction": "MA", "$select": "weekendingdate,totalconfc19newadm,totalconfc19newadmhosprep",
              "$order": "weekendingdate", "$limit": "5000"}
    resp = http.get(CDC_URL, params=params, timeout=120)
    resp.raise_for_status()
    return http.require(resp.content, CDC_URL, b'"weekendingdate"', "CSV").decode()


def weekly_covid(csv_text: str) -> pl.DataFrame:
    """Confirmed COVID-19 admissions in Massachusetts (thousands) for the Monday-to-Sunday week ending on each
    CDC Saturday; weeks reported by too few hospitals are interpolated."""
    raw = pl.read_csv(io.StringIO(csv_text), infer_schema=False).select(
        pl.col("weekendingdate").str.slice(0, 10).str.to_date("%Y-%m-%d").alias("week_end"),
        pl.col("totalconfc19newadm").cast(pl.Float64, strict=False).alias("admissions"),
        pl.col("totalconfc19newadmhosprep").cast(pl.Float64, strict=False).alias("hospitals"))
    usual = raw["hospitals"].median()
    reported = pl.col("hospitals").fill_null(0) >= MIN_REPORTING * usual
    return (raw.sort("week_end")
            .with_columns((~reported).alias("covid_interpolated"),
                          pl.when(reported).then(pl.col("admissions")).interpolate().alias("admissions"))
            .select((pl.col("week_end") - pl.duration(days=5)).alias("week_start"),
                    (pl.col("admissions") / 1000).round(4).alias(COVID), "covid_interpolated"))


def inputs(snow: pl.DataFrame, covid: pl.DataFrame) -> pl.DataFrame:
    """One row per week: snow on the ground (missing weeks interpolated) and COVID-19 admissions (0 before the
    CDC series starts)."""
    first = covid["week_start"].min()
    return (build_weeks().select("week_start")
            .join(snow, on="week_start", how="left").join(covid, on="week_start", how="left")
            .sort("week_start")
            .with_columns(*[pl.col(c).cast(pl.Float64).interpolate().fill_null(strategy="forward")
                            .fill_null(strategy="backward").alias(c) for c in SNOW],
                          pl.when(pl.col("week_start") < first).then(0.0).otherwise(pl.col(COVID)).alias(COVID),
                          pl.col("covid_interpolated").fill_null(False)))


def trend(df: pl.DataFrame, every: int) -> list[np.ndarray]:
    """Time in weeks and a hinge at every `every` weeks: a piecewise-linear trend."""
    t = ((df["week_start"] - df["week_start"].min()).dt.total_days() / 7).to_numpy().astype(float)
    return [t, *[np.maximum(0.0, t - k) for k in np.arange(every, t.max(), every)]]


def variants(df: pl.DataFrame, family: str) -> dict[str, list[np.ndarray]]:
    """The extra columns of each variant, for one target and family."""
    col = lambda c: [df[c].cast(pl.Float64).to_numpy()]
    out = {"without": []}
    if family == mc.TREES:
        out["trend: the time itself"] = trend(df, 10 ** 6)[:1]
    else:
        out |= {f"trend: a bend every {k} weeks": trend(df, k) for k in TREND_WEEKS}
    return out | {"snow depth": col("snow_depth_cm"), "days with snow on the ground": col("snow_cover_days"),
                  "COVID-19 admissions": col(COVID)}


def typical(se: np.ndarray) -> float:
    return 100 * (math.exp(math.sqrt(se.mean())) - 1)


def check(table: pl.DataFrame) -> pl.DataFrame:
    rows = []
    for target in mc.TARGETS:
        df = mc.prepare(table, target)
        y = df["y"].to_numpy()
        blocks = df["block"].to_numpy()
        counts, which = sc.month_draws(blocks)
        everything = np.arange(len(df))
        episodes = {name: (blocks >= a) & (blocks <= b) for name, (a, b) in EPISODES.items()}
        for family in FAMILIES:
            x = mc.design(df, family, ["presence_index"])
            se = {name: (y - mc.held_out_predictions(df, np.column_stack([x, *extra]), family)[0]) ** 2
                  for name, extra in variants(df, family).items()}
            for name, s in se.items():
                ratio, low, high = sc.rmse_ratio(s, se["without"], everything, counts, which)
                rows.append({"target": target, "family": family, "input": name, "weeks": len(df),
                             "typical_error_pct": typical(s), "change_pct": 100 * (ratio - 1),
                             "change_pct_low": 100 * (low - 1), "change_pct_high": 100 * (high - 1),
                             **{f"typical_error_{e.replace(' ', '_').lower()}_pct": typical(s[m])
                                for e, m in episodes.items()}})
    return pl.DataFrame(rows)


def structure(pred: pl.DataFrame) -> pl.DataFrame:
    """For the stack with all inputs: the correlation of consecutive weeks' held-out errors, the share of its
    squared error that is each month's mean error, and the months with the most squared error."""
    rows = []
    for target in mc.TARGETS:
        d = (pred.filter((pl.col("target") == target) & (pl.col("inputs") == sc.SETS[0])).sort("week_start")
             .with_columns((pl.col("y") - pl.col(sc.STACK)).alias("error")))
        e = d["error"].to_numpy()
        consecutive = (d["week_start"].diff().dt.total_days() == 7).fill_null(False).to_numpy()[1:]
        total = float((e ** 2).sum())
        months = (d.group_by("block").agg(pl.col("error").mean().alias("mean_error"),
                                          (pl.col("error") ** 2).sum().alias("sq"), pl.len().alias("weeks"))
                  .with_columns((pl.col("sq") / total * 100).alias("share_pct")).sort("sq", descending=True))
        month_part = float((months["mean_error"] ** 2 * months["weeks"]).sum() / total)
        rows.append({"target": target, "item": "all weeks", "weeks": len(d),
                     "lag1_correlation": float(np.corrcoef(e[:-1][consecutive], e[1:][consecutive])[0, 1]),
                     "month_mean_share_pct": 100 * month_part, "share_pct": 100.0, "mean_error": float(e.mean())})
        rows += [{"target": target, "item": r["block"], "weeks": r["weeks"], "share_pct": r["share_pct"],
                  "mean_error": r["mean_error"]} for r in months.head(TOP_MONTHS).iter_rows(named=True)]
    return pl.DataFrame(rows)


def main() -> None:
    weekly = inputs(weekly_snow(download_snow()), weekly_covid(download_covid()))
    weekly.write_csv(PROCESSED / "misses_inputs_weekly.csv")
    table = ms.weekly_table().join(weekly.drop("covid_interpolated"), on="week_start", how="left")
    pred = pl.read_csv(PROCESSED / "stack_checks_predictions.csv", try_parse_dates=True)
    st = structure(pred).with_columns(pl.selectors.float().round(4))
    st.write_csv(PROCESSED / "misses_structure.csv")
    out = check(table).with_columns(pl.selectors.float().round(4))
    out.write_csv(PROCESSED / "misses_check.csv")
    with pl.Config(tbl_rows=200, tbl_cols=-1, tbl_width_chars=220):
        print(st)
        print(out)


if __name__ == "__main__":
    main()
