"""Does the station-closure flag of mbta.py find the subway closures that were actually scheduled?

The travel models take the share of station-days closed as an input, and that flag is read from the entries
themselves (a station-day below half of its usual level, after the whole system's change that day). There is no
public archive of past MBTA closures to check it against day by day; the City of Boston's review of the 2024 Track
Improvement Program gives, for each line, the number of days of planned closures in 2024. Here each gated station is
matched to its lines (MBTA V3 API), and the days of 2024 on which the flag finds at least one, or at least two,
study-area stations of a line closed are counted against those numbers. The longest run of flagged days is given
too, since a run that matches no planned closure points to something else (the Blue Line was fare-free, its gates
open, while the Sumner Tunnel was shut in July 2024).

Source: City of Boston, "Diversions: 2024 Review and 2025 Outlook" (March 2025), appendix 4.1 "MBTA
Accomplishments": Red Line 80 full days of closures; Orange Line 43 full days and 6 more on weekends and early
access; Green Line 67 and 9; Blue Line 14 and 3.

Needs data/interim/mbta/station_daily.parquet (make mbta) and the MBTA V3 API.

Output: data/processed/closure_flag_check.csv, one row per line: documented 2024 closure days, flagged days with at
least one and at least two closed study-area stations, and the longest run of flagged days (two or more stations).
"""

import polars as pl

from boston_breathes import http, mbta
from boston_breathes.paths import INTERIM, PROCESSED

YEAR = 2024
DOCUMENTED = {"Red": 80, "Orange": 43 + 6, "Green": 67 + 9, "Blue": 14 + 3}
ROUTES = {"Red": ["Red"], "Orange": ["Orange"], "Green": ["Green-B", "Green-C", "Green-D", "Green-E"],
          "Blue": ["Blue"]}


def station_lines() -> pl.DataFrame:
    """The parent station of every stop on each line, from the MBTA V3 API."""
    rows = []
    for line, routes in ROUTES.items():
        for route in routes:
            resp = http.get(mbta.STOPS_URL, params={"filter[route]": route}, timeout=60)
            resp.raise_for_status()
            rows += [{"line": line, "stop_id": s["id"]} for s in resp.json()["data"]]
    return pl.DataFrame(rows).unique()


def line_days(flagged: pl.DataFrame, lines: pl.DataFrame, area: pl.DataFrame) -> pl.DataFrame:
    """For each line and day, how many of its study-area stations the flag finds closed."""
    return (flagged.join(area, on="stop_id").join(lines, on="stop_id")
            .group_by("line", "date").agg(pl.col("closed").sum().alias("closed_stations")))


def longest_run(days: pl.Series) -> tuple:
    """The first and last day of the longest run of consecutive days, and its length."""
    if days.is_empty():
        return None, None, 0
    d = pl.DataFrame({"date": days.sort()}).with_columns(
        (pl.col("date").diff().dt.total_days().fill_null(2) > 1).cum_sum().alias("run"))
    runs = d.group_by("run").agg(pl.col("date").min().alias("start"), pl.col("date").max().alias("end"), pl.len())
    best = runs.sort("len", "start", descending=[True, False]).row(0, named=True)
    return best["start"], best["end"], best["len"]


def compare(per_day: pl.DataFrame, year: int = YEAR) -> pl.DataFrame:
    rows = []
    for line, documented in DOCUMENTED.items():
        d = per_day.filter((pl.col("line") == line) & (pl.col("date").dt.year() == year))
        two = d.filter(pl.col("closed_stations") >= 2)["date"]
        start, end, length = longest_run(two)
        rows.append({"line": line, "documented_days": documented,
                     "flagged_days_one_station": int((d["closed_stations"] >= 1).sum()),
                     "flagged_days_two_stations": len(two),
                     "longest_run_start": start, "longest_run_end": end, "longest_run_days": length})
    return pl.DataFrame(rows)


def main() -> None:
    flagged = mbta.closed_days(pl.read_parquet(INTERIM / "mbta" / "station_daily.parquet"))
    area = pl.read_csv(PROCESSED / "mbta_stations.csv").filter(pl.col("in_study_area")).select("stop_id")
    out = compare(line_days(flagged, station_lines(), area))
    out.write_csv(PROCESSED / "closure_flag_check.csv")
    with pl.Config(tbl_cols=-1, tbl_width_chars=200):
        print(out)


if __name__ == "__main__":
    main()
