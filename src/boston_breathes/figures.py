"""Figures of the processed data, as PNG images and an interactive HTML page.

Each chart is defined once (Vega-Lite, through Altair) and written twice:
  * figures/<name>.png               - static image (light theme) for reports
  * figures/<section>_<title>.html   - interactive page: hover tooltips, light
                                       and dark themes, and a table under each
                                       chart with the values it shows

Section A, "What data we have":
  A1 coverage of every dataset over the study period
  A2 weekly Bluebikes trips and network size
  A3 academic calendars of the universities with collected calendars
  A4 fall enrollment of the largest institutions, in person and online only

Section B, "The Student Presence Index":
  B5 the index by week, with summer and the COVID-19 years marked
  B6 the academic year, one line per year
  B7 resident population when students leave: the possible range and the
      estimate from travel records

Section C, "Do travel records follow the students?":
  C8, C9 campus activity per away activity against the index (Bluebikes, MBTA)
  C10 correlation between the two, year by year
  C11 campus activity in break weeks
  C12 street counts, September against June

Section D, "Where campuses and stations are":
  D13, D14 campus zones and the Bluebikes and MBTA stations of the study area

Section E, "A year in Greater Boston":
  E15 an academic year week by week: a year select, week slider and play
      button above tiles for the selected week, the population range over
      the year and the largest universities' calendars

Colors follow the project's chart palette (validated for color-vision
deficiency); identity is never carried by color alone.

The pages are self-contained: the Vega libraries are downloaded once from the
npm registry (checked against the registry's published sha512), cached in
data/raw/vendor/, and embedded, so a page works offline.
"""

import base64
import functools
import hashlib
import html
import io
import json
import math
import tarfile
import textwrap
from datetime import date, timedelta

import altair as alt
import polars as pl
import vl_convert as vlc

from boston_breathes import evaluate_presence as ev
from boston_breathes import joint_population as jp
from boston_breathes import population_model as pm
from boston_breathes import weekend_riders as wr
from boston_breathes import http
from boston_breathes.campus import CAMPUS_M, MAJOR_MIN_STUDENTS, NEAR_M
from boston_breathes.municipalities import MA_CRS, load_towns
from boston_breathes.paths import PROCESSED, RAW, ROOT, STUDY_AREA
from boston_breathes.presence import COVID_END, COVID_ONSET, COVID_START, COVID_YEAR_END, fall_year

FIGURES = ROOT / "figures"
VENDOR_DIR = RAW / "vendor"
NPM_REGISTRY = "https://registry.npmjs.org"
# Library versions matching the Vega-Lite schema Altair writes.
VENDOR = [("vega", "5.30.0", "build/vega.min.js"), ("vega-lite", "5.20.1", "build/vega-lite.min.js"),
          ("vega-embed", "6.26.0", "build/vega-embed.min.js")]
alt.data_transformers.disable_max_rows()

THEMES = {
    "light": {
        "surface": "#fcfcfb", "page": "#f9f9f7", "ink": "#0b0b0b", "ink2": "#52514e", "muted": "#898781",
        "grid": "#e1e0d9", "axis": "#c3c2b7", "border": "rgba(11,11,11,0.10)",
        "series1": "#2a78d6", "series2": "#eb6834", "series3": "#1baf7a",
        # Ordinal blue ramp, least to most; validated light end >= 2:1 on the surface.
        "ordinal": ["#86b6ef", "#3987e5", "#184f95"],
        "neutral": "#e1e0d9",
    },
    "dark": {
        "surface": "#1a1a19", "page": "#0d0d0d", "ink": "#f0efec", "ink2": "#c3c2b7", "muted": "#898781",
        "grid": "#2c2c2a", "axis": "#383835", "border": "rgba(255,255,255,0.10)",
        "series1": "#3987e5", "series2": "#d95926", "series3": "#199e70",
        "ordinal": ["#184f95", "#3987e5", "#86b6ef"],
        "neutral": "#383835",
    },
}
FONT_HTML = 'system-ui, -apple-system, "Segoe UI", sans-serif'
FONT_PNG = "Liberation Sans"  # the system sans available to the PNG renderer
WIDTH = 760


def vega_config(t: dict, font: str) -> dict:
    """Chart chrome: recessive hairline grid and axes, text in ink tokens."""
    return {
        "background": t["surface"],
        "font": font,
        "padding": 12,
        "view": {"stroke": None},
        "axis": {
            "domainColor": t["axis"], "tickColor": t["axis"], "gridColor": t["grid"], "gridWidth": 1,
            "labelColor": t["muted"], "titleColor": t["ink2"], "labelFontSize": 11, "titleFontSize": 11,
            "titleFontWeight": "normal",
        },
        "legend": {
            "labelColor": t["ink2"], "titleColor": t["ink2"], "labelFontSize": 11, "titleFontSize": 11,
            "titleFontWeight": "normal", "orient": "top", "direction": "horizontal", "labelLimit": 420,
        },
        "header": {
            "labelColor": t["ink"], "labelFontSize": 12, "labelFontWeight": 600,
            "labelAnchor": "start", "labelAlign": "left", "titleColor": t["ink2"],
        },
        "title": {
            "color": t["ink"], "subtitleColor": t["ink2"], "anchor": "start", "fontSize": 15,
            "fontWeight": 600, "subtitleFontSize": 12, "subtitlePadding": 6, "offset": 14,
        },
        "text": {"color": t["ink2"], "font": font},
    }


def read(name: str, **kwargs) -> pl.DataFrame:
    return pl.read_csv(PROCESSED / name, try_parse_dates=True, **kwargs)


def iso(df: pl.DataFrame, *cols: str) -> pl.DataFrame:
    """Dates as ISO text, so the chart data is plain JSON."""
    return df.with_columns(pl.col(c).dt.strftime("%Y-%m-%d") for c in cols)


def runs(df: pl.DataFrame, flag: str, start: str = "week_start", days: int = 7) -> list[tuple[date, date, bool]]:
    """Contiguous runs of a boolean flag over consecutive periods: (first day, last day, flag)."""
    out = []
    for value, group in df.sort(start).with_columns(
        (pl.col(flag) != pl.col(flag).shift()).fill_null(True).cum_sum().alias("_run")
    ).group_by("_run", maintain_order=True):
        out.append((group[start].min(), group[start].max() + timedelta(days=days - 1), bool(group[flag][0])))
    return out


def academic_year_columns() -> list[pl.Expr]:
    """Academic year of each week (by its Thursday, August to July) and its place on a reference year.

    The reference year runs from August 2003 to July 2004 (a leap year), so weeks of different academic
    years line up on one month axis.
    """
    thursday = pl.col("week_start") + pl.duration(days=3)
    ref_thursday = pl.date(pl.when(thursday.dt.month() >= 8).then(2003).otherwise(2004),
                           thursday.dt.month(), thursday.dt.day())
    fy = fall_year(pl.col("week_start"))
    return [
        fy.alias("fy"),
        pl.format("{}-{}", fy, (fy + 1).mod(100).cast(pl.Utf8).str.zfill(2)).alias("academic_year"),
        (ref_thursday - pl.duration(days=3)).alias("ref_start"),
        (ref_thursday + pl.duration(days=4)).alias("ref_end"),
    ]


def month_axis(**kwargs) -> alt.Axis:
    return alt.Axis(format="%b", tickCount="month", grid=False, domain=False, labelAlign="left", **kwargs)


REFERENCE_YEAR = ["2003-08-01", "2004-08-01"]


# ------------------------------------------------------------------ A1 coverage

OBSERVED, FILLED, COUNT_DAY = "Observed", "Filled in (carried forward, held flat or estimated)", "Count day"
GROUPS = ["Travel and weather", "Students and universities", "Resident population"]


def coverage_rows() -> pl.DataFrame:
    """Time spans covered by each dataset, from the processed files themselves."""
    rows: list[dict] = []

    def add(group, dataset, start, end, kind, detail):
        rows.append({"group": group, "dataset": dataset, "start": start, "end": end, "kind": kind, "detail": detail})

    qa = read("bluebikes_monthly_qa.csv")
    first, last = str(qa["month"].min()), str(qa["month"].max())
    bb_start = date(int(first[:4]), int(first[4:]), 1)
    bb_end = (date(int(last[:4]) + int(last[4:]) // 12, int(last[4:]) % 12 + 1, 1) - timedelta(days=1))
    add(GROUPS[0], "Bluebikes trips", bb_start, bb_end, OBSERVED, f"{len(qa)} monthly trip files")
    weekly = read("bluebikes_weekly.csv")
    age_end = weekly.filter(pl.col("age_known_trips") > 0)["week_start"].max() + timedelta(days=6)
    add(GROUPS[0], "Bluebikes rider age", bb_start, age_end, OBSERVED, "birth year published until April 2020")
    stations = read("mbta_stations.csv")
    add(GROUPS[0], "MBTA gated entries", stations["first_date"].min(), stations["last_date"].max(), OBSERVED,
        f"{len(stations)} gated stations")
    for d in read("boston_street_counts.csv")["date"].unique().sort():
        add(GROUPS[0], "Boston street counts", d, d, COUNT_DAY, "24-hour bicycle and motor-vehicle counts")
    weather = read("weather_daily.csv")
    add(GROUPS[0], "Weather (Logan Airport)", weather["date"].min(), weather["date"].max(), OBSERVED, "NOAA daily")

    presence = read("student_presence_weekly.csv")
    for s, e, imputed in runs(presence, "enrollment_imputed"):
        add(GROUPS[1], "IPEDS fall enrollment", s, e, FILLED if imputed else OBSERVED,
            "nearest published fall used" if imputed else "falls 2015 onward as published")
    tg = read("cambridge_town_gown.csv").filter(pl.col("fall_year") >= 2014)
    add(GROUPS[1], "Cambridge Town Gown reports", date(tg["fall_year"].min(), 8, 1),
        date(tg["fall_year"].max() + 1, 7, 31), OBSERVED, "Cambridge universities only, one report a year")
    calendar = read("academic_calendar.csv")
    for (year,), g in calendar.group_by("academic_year", maintain_order=True):
        start_year = int(year[:4])
        estimated = g.filter(pl.col("status") == "estimated")
        add(GROUPS[1], f"Academic calendars ({calendar['unitid'].n_unique()} universities)",
            date(start_year, 8, 1), date(start_year + 1, 7, 31),
            OBSERVED, f"{len(estimated)} of {len(g)} dates estimated" if len(estimated) else "all dates verified")
    add(GROUPS[1], "COVID-19 university policies", COVID_END + timedelta(days=1), COVID_YEAR_END, OBSERVED,
        "teaching mode and housing, fall 2020 and spring 2021")
    acs = read("student_residents_annual.csv")
    first_acs, last_acs = acs["acs_year"].min(), acs["acs_year"].max()
    acs_weeks = presence.select("week_start").with_columns(
        ~fall_year(pl.col("week_start")).is_between(first_acs, last_acs).alias("outside")
    )
    for s, e, outside in runs(acs_weeks, "outside"):
        add(GROUPS[1], "ACS resident students", s, e, FILLED if outside else OBSERVED,
            "nearest 5-year estimate used" if outside else f"5-year estimates {first_acs - 4}-{first_acs} to {last_acs - 4}-{last_acs}")

    population = read("population_weekly.csv")
    for s, e, extrapolated in runs(population, "extrapolated"):
        add(GROUPS[2], "Census population estimates", s, e, FILLED if extrapolated else OBSERVED,
            "held at the latest July 1 estimate" if extrapolated else "interpolated between July 1 estimates")

    lo, hi = date(2015, 1, 1), date(2026, 12, 31)
    return (
        pl.DataFrame(rows)
        .with_columns(pl.col("start").clip(lo, hi), pl.col("end").clip(lo, hi))
        .filter(pl.col("start") <= pl.col("end"))
    )


def coverage_chart(t: dict) -> alt.TopLevelMixin:
    df = iso(coverage_rows(), "start", "end")
    order = list(dict.fromkeys(df["dataset"].to_list()))
    base = alt.Chart(df).encode(
        y=alt.Y("dataset:N", sort=order, title=None, axis=alt.Axis(labelColor=t["ink2"], labelLimit=240, ticks=False, domain=False)),
        tooltip=[alt.Tooltip("dataset:N", title="Dataset"), alt.Tooltip("kind:N", title="Coverage"),
                 alt.Tooltip("start:T", title="From", format="%b %d, %Y"),
                 alt.Tooltip("end:T", title="To", format="%b %d, %Y"), alt.Tooltip("detail:N", title="Note")],
    )
    color = alt.Color("kind:N", title=None, scale=alt.Scale(domain=[OBSERVED, FILLED, COUNT_DAY],
                                                            range=[t["series1"], t["ordinal"][0], t["series1"]]),
                      legend=alt.Legend(values=[OBSERVED, FILLED], labelLimit=420))
    x = alt.X("start:T", title=None, scale=alt.Scale(domain=["2015-01-01", "2026-12-31"]),
              axis=alt.Axis(format="%Y", tickCount="year", grid=True, labelAlign="left", labelOffset=4))
    bars = base.transform_filter(alt.datum.kind != COUNT_DAY).mark_bar(
        height=12, cornerRadius=4, stroke=t["surface"], strokeWidth=2
    ).encode(x=x, x2="end:T", color=color)
    ticks = base.transform_filter(alt.datum.kind == COUNT_DAY).mark_tick(
        thickness=2, size=14, color=t["series1"]
    ).encode(x=x)
    return (
        alt.layer(bars, ticks)
        .properties(width=WIDTH - 260, height=alt.Step(24))
        .facet(row=alt.Row("group:N", sort=GROUPS, title=None,
                           header=alt.Header(labelOrient="top", labelPadding=6)))
        .resolve_scale(y="independent")
        .properties(spacing=10)
    )


def coverage_table() -> pl.DataFrame:
    df = coverage_rows()
    days = df.filter(pl.col("kind") == COUNT_DAY)
    spans = df.filter(pl.col("kind") != COUNT_DAY).select("group", "dataset", "kind", "start", "end", "detail")
    count_row = pl.DataFrame({
        "group": [GROUPS[0]], "dataset": ["Boston street counts"], "kind": [f"{len(days)} count days"],
        "start": [days["start"].min()], "end": [days["end"].max()], "detail": ["about 90 locations, a few days a year"],
    })
    return pl.concat([spans, count_row]).rename(
        {"group": "Group", "dataset": "Dataset", "kind": "Coverage", "start": "From", "end": "To", "detail": "Note"}
    )


# ------------------------------------------------------------------ A2 Bluebikes


COMPACT = "datum.value == 0 ? '0' : replace(format(datum.value, '~s'), 'k', 'K')"


YEAR_AXIS = alt.Axis(format="%Y", tickCount="year")
STUDY_X = alt.Scale(domain=["2014-12-29", "2026-12-31"])  # the weekly timeline, without a stray 2027 tick
WEEK_TOOLTIP = alt.Tooltip("week_start:T", title="Week of", format="%b %d, %Y")


def crosshair(df: pl.DataFrame, name: str, tooltip: list, t: dict, height: int, scale: alt.Scale | None = None):
    """Hovering anywhere in a week's column selects the week: an invisible column per week carries the
    tooltip, and a hairline marks the week. Returns (columns, rule, selection)."""
    hover = alt.selection_point(name=name, on="pointerover", nearest=False, fields=["week_start"],
                                empty=False, clear="pointerout")
    columns = alt.Chart(df).mark_bar(opacity=0, clip=True).encode(
        x=alt.X("week_start:T", title=None, axis=YEAR_AXIS, scale=scale or alt.Undefined), x2="week_end:T",
        y=alt.value(0), y2=alt.value(height), tooltip=tooltip,
    ).add_params(hover)
    rule = alt.Chart(df).mark_rule(color=t["muted"], strokeWidth=1).encode(
        x="week_start:T", opacity=alt.condition(hover, alt.value(1), alt.value(0))
    )
    return columns, rule, hover


def week_hover(df: pl.DataFrame, value: str, label: str, fmt: str, t: dict, color: str, height: int):
    """Line with a crosshair: hovering anywhere in a week's column shows its value."""
    base = alt.Chart(df).encode(x=alt.X("week_start:T", title=None, axis=YEAR_AXIS))
    line = base.mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round", color=color).encode(
        y=alt.Y(f"{value}:Q", title=label, axis=alt.Axis(labelExpr=fmt, tickCount=4, domain=False, ticks=False,
                                                        minExtent=40))
    )
    columns, rule, hover = crosshair(
        df, f"hover_{value}", [WEEK_TOOLTIP, alt.Tooltip(f"{value}:Q", title=label, format=",.0f")], t, height)
    dot = base.mark_circle(size=70, color=color, stroke=t["surface"], strokeWidth=2, opacity=1).encode(
        y=f"{value}:Q"
    ).transform_filter(hover)
    last = df.tail(1)
    end_label = alt.Chart(last).mark_text(align="left", dx=6, fontSize=11, color=t["ink2"]).encode(
        x="week_start:T", y=f"{value}:Q", text=alt.Text(f"{value}:Q", format=",.0f")
    )
    return alt.layer(columns, line, rule, dot, end_label).properties(width=WIDTH - 120, height=height)


def lockdown_band(t: dict, height: int, label: bool = True):
    band = pl.DataFrame({"start": [COVID_START.isoformat()], "end": [COVID_END.isoformat()], "label": ["COVID-19 lockdown"]})
    rect = alt.Chart(band).mark_rect(color=t["neutral"], opacity=0.6).encode(
        x="start:T", x2="end:T", y=alt.value(0), y2=alt.value(height)
    )
    if not label:
        return rect
    text = alt.Chart(band).mark_text(align="left", baseline="top", dx=4, dy=4, fontSize=10, color=t["muted"]).encode(
        x="start:T", y=alt.value(0), text="label:N"
    )
    return rect + text


def bluebikes_data() -> pl.DataFrame:
    df = read("bluebikes_weekly.csv").filter(pl.col("complete_week")).select(
        "week_start", "trips", "avg_daily_active_stations"
    ).with_columns((pl.col("week_start") + timedelta(days=7)).alias("week_end"))
    return iso(df, "week_start", "week_end")


def bluebikes_chart(t: dict) -> alt.TopLevelMixin:
    df = bluebikes_data()
    trips = alt.layer(lockdown_band(t, 220), week_hover(df, "trips", "Trips per week", COMPACT, t, t["series1"], 220))
    stations = alt.layer(lockdown_band(t, 120, label=False), week_hover(
        df, "avg_daily_active_stations", "Stations in use per day", COMPACT, t, t["series1"], 120))
    return alt.vconcat(
        trips.properties(title=alt.Title("Weekly trips", fontSize=12, fontWeight=600, color=t["ink"])),
        stations.properties(title=alt.Title("Network size: average stations in use per day", fontSize=12,
                                            fontWeight=600, color=t["ink"])),
        spacing=18,
    ).resolve_scale(x="shared")


def bluebikes_table() -> pl.DataFrame:
    df = read("bluebikes_weekly.csv").filter(pl.col("complete_week"))
    return (
        df.group_by(pl.col("week_start").dt.year().alias("Year"))
        .agg(pl.len().alias("Complete weeks"), pl.col("trips").sum().alias("Trips"),
             pl.col("trips").max().alias("Busiest week"),
             pl.col("avg_daily_active_stations").mean().round(0).alias("Stations in use per day (average)"))
        .sort("Year")
    )


# ------------------------------------------------------------------ A3 calendars

IN_SESSION, PARTIAL, BREAK, SUMMER = "In session all week", "In session part of the week", "Break", "Summer break"
def calendar_order() -> list[str]:
    """Universities with collected calendars, largest (in-person students in the latest fall) first."""
    collected = read("academic_calendar.csv", schema_overrides={"unitid": pl.Utf8}).select(
        "unitid", "institution").unique()
    e = read("enrollment_annual.csv", schema_overrides={"unitid": pl.Utf8})
    latest = e.filter(pl.col("fall_year") == e["fall_year"].max()).select("unitid", "in_person")
    return (collected.join(latest, on="unitid", how="left")
            .sort("in_person", "institution", descending=[True, False], nulls_last=True)["institution"].to_list())


def calendar_coverage_note() -> str:
    e = read("enrollment_annual.csv", schema_overrides={"unitid": pl.Utf8})
    year = e["fall_year"].max()
    latest = e.filter(pl.col("fall_year") == year)
    collected = set(read("academic_calendar.csv", schema_overrides={"unitid": pl.Utf8})["unitid"])
    share = latest.filter(pl.col("unitid").is_in(list(collected)))["in_person"].sum() / latest["in_person"].sum()
    return (f"{len(collected)} universities, with {share:.0%} of fall {year} in-person students, have collected "
            "calendars; the other institutions follow their enrollment-weighted average. Largest first.")


def calendar_data() -> pl.DataFrame:
    weekly = read("academic_weekly.csv", schema_overrides={"unitid": pl.Utf8})
    calendar = read("academic_calendar.csv", schema_overrides={"unitid": pl.Utf8})
    estimated = (
        calendar.filter(pl.col("status") == "estimated")
        .group_by("unitid", "academic_year")
        .agg(pl.col("event").str.replace_all("_", " ").sort().str.join(", ").alias("estimated_events"))
    )
    return (
        weekly.with_columns(academic_year_columns())
        .join(estimated, on=["unitid", "academic_year"], how="left")
        .with_columns(
            pl.when(pl.col("days_in_session") == 7).then(pl.lit(IN_SESSION))
            .when(pl.col("days_in_session") > 0).then(pl.lit(PARTIAL))
            .when(pl.col("summer_break_days") > 0).then(pl.lit(SUMMER))
            .otherwise(pl.lit(BREAK)).alias("state"),
            (pl.col("week_start") + pl.duration(days=6)).alias("week_end"),
            (pl.col("academic_year").str.replace("-", "–")
             + pl.when(pl.col("estimated_events").is_not_null()).then(pl.lit(" *")).otherwise(pl.lit("")))
            .alias("year_label"),
            pl.col("estimated_events").fill_null("none (all verified)"),
        )
    )


def calendar_chart(t: dict) -> alt.TopLevelMixin:
    df = iso(calendar_data(), "week_start", "ref_start", "ref_end")
    panels = []
    for name in calendar_order():
        sub = df.filter(pl.col("institution") == name)
        labels = sub.select("academic_year", "year_label").unique().sort("academic_year")["year_label"].to_list()
        # The estimated dates are listed once per year and looked up, not repeated on every week.
        years = sub.select("year_label", "estimated_events").unique().sort("year_label")
        weeks = sub.select("year_label", "week_start", "ref_start", "ref_end", "state", "days_in_session")
        panels.append(
            alt.Chart(weeks).transform_lookup(
                lookup="year_label", from_=alt.LookupData(years, "year_label", ["estimated_events"])
            ).transform_calculate(institution=json.dumps(name))
            .mark_rect(stroke=t["surface"], strokeWidth=1).encode(
                x=alt.X("ref_start:T", title=None, scale=alt.Scale(domain=REFERENCE_YEAR), axis=month_axis()),
                x2="ref_end:T",
                y=alt.Y("year_label:N", sort=labels, title=None,
                        axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelFontSize=10)),
                color=alt.Color("state:N", title=None,
                                scale=alt.Scale(domain=[IN_SESSION, PARTIAL, BREAK, SUMMER],
                                                range=[t["ordinal"][2], t["ordinal"][1], t["ordinal"][0], t["neutral"]])),
                tooltip=[alt.Tooltip("institution:N", title="University"),
                         alt.Tooltip("week_start:T", title="Week of", format="%b %d, %Y"),
                         alt.Tooltip("state:N", title="Status"),
                         alt.Tooltip("days_in_session:Q", title="Days in session"),
                         alt.Tooltip("estimated_events:N", title="Estimated dates this year")],
            ).properties(width=330, height=alt.Step(11), title=alt.Title(name, fontSize=12, fontWeight=600,
                                                                          color=t["ink"]))
        )
    rows = [alt.hconcat(*panels[i:i + 2], spacing=24) for i in range(0, len(panels), 2)]
    return alt.vconcat(*rows, spacing=18).resolve_scale(color="shared")


def calendar_table() -> pl.DataFrame:
    df = calendar_data()
    return (
        df.group_by("institution", "academic_year")
        .agg((pl.col("state") == IN_SESSION).sum().alias("Weeks fully in session"),
             (pl.col("state") == PARTIAL).sum().alias("Weeks partly in session"),
             (pl.col("state") == BREAK).sum().alias("Break weeks"),
             (pl.col("state") == SUMMER).sum().alias("Summer weeks"),
             pl.col("estimated_events").first().alias("Estimated dates"))
        .sort("institution", "academic_year")
        .rename({"institution": "University", "academic_year": "Academic year"})
    )


# ------------------------------------------------------------------ A4 enrollment

TOP_N = 8
SHORT_NAMES = {"University of Massachusetts-Boston": "UMass Boston", "Massachusetts Institute of Technology": "MIT"}
OTHER = "All other institutions"
IN_PERSON, ONLINE = "In person", "Online only"


def enrollment_data() -> pl.DataFrame:
    e = read("enrollment_annual.csv", schema_overrides={"unitid": pl.Utf8}).with_columns(
        pl.when(pl.col("unitid").is_in(["167358", "482705"])).then(pl.lit("Northeastern (2 IPEDS records)"))
        .otherwise(pl.col("name").replace(SHORT_NAMES)).alias("institution"),
        pl.col("distance_only").fill_null(0),
    )
    size = e.filter(pl.col("fall_year") == 2019).group_by("institution").agg(pl.col("total").sum()).sort(
        "total", descending=True)
    top = size["institution"].head(TOP_N).to_list()
    n_other = e.filter(~pl.col("institution").is_in(top))["institution"].n_unique()
    grouped = e.with_columns(
        pl.when(pl.col("institution").is_in(top)).then(pl.col("institution"))
        .otherwise(pl.lit(f"{OTHER} ({n_other})")).alias("institution")
    ).group_by("institution", "fall_year").agg(
        pl.col("in_person").sum(), pl.col("distance_only").sum().alias("online_only"), pl.col("total").sum()
    )
    order = top + [f"{OTHER} ({n_other})"]
    return grouped.with_columns(
        pl.col("institution").replace_strict({n: i for i, n in enumerate(order)}).alias("rank")
    ).sort("rank", "fall_year")


def enrollment_chart(t: dict) -> alt.TopLevelMixin:
    df = enrollment_data()
    order = df.sort("rank")["institution"].unique(maintain_order=True).to_list()
    tooltip = [alt.Tooltip("institution:N", title="Institution"), alt.Tooltip("fall_year:O", title="Fall"),
               alt.Tooltip("in_person:Q", title=IN_PERSON, format=","),
               alt.Tooltip("online_only:Q", title=ONLINE, format=","), alt.Tooltip("total:Q", title="Total", format=",")]
    legend_scale = alt.Scale(domain=[IN_PERSON, ONLINE], range=[t["series1"], t["series2"]])
    panels = []
    for name in order:
        sub = df.filter(pl.col("institution") == name).with_columns(
            pl.lit(IN_PERSON).alias("k1"), pl.lit(ONLINE).alias("k2"))
        base = alt.Chart(sub).encode(
            x=alt.X("fall_year:O", title=None, axis=alt.Axis(labelAngle=0, labelExpr="'’' + slice(datum.label, 2)",
                                                            ticks=False, domainColor=t["axis"])),
            tooltip=tooltip,
        )
        y = alt.Y("in_person:Q", title=None, axis=alt.Axis(labelExpr=COMPACT, tickCount=3, domain=False, ticks=False,
                                                          minExtent=34, labelFlush=True))
        inner = base.mark_bar(size=14, stroke=t["surface"], strokeWidth=2).encode(
            y=y, color=alt.Color("k1:N", title=None, scale=legend_scale))
        outer = base.mark_bar(size=14, stroke=t["surface"], strokeWidth=2, cornerRadiusTopLeft=4,
                              cornerRadiusTopRight=4).encode(
            y="in_person:Q", y2="total:Q", color=alt.Color("k2:N", title=None, scale=legend_scale))
        panels.append(alt.layer(inner, outer).properties(
            width=205, height=110, title=alt.Title(name, fontSize=11, fontWeight=600, color=t["ink"], limit=215)))
    rows = [alt.hconcat(*panels[i:i + 3], spacing=22) for i in range(0, len(panels), 3)]
    return alt.vconcat(*rows, spacing=16).resolve_scale(color="shared")


def enrollment_table() -> pl.DataFrame:
    df = enrollment_data()
    return df.select(
        pl.col("institution").alias("Institution"), pl.col("fall_year").alias("Fall"),
        pl.col("in_person").alias(IN_PERSON), pl.col("online_only").alias(ONLINE), pl.col("total").alias("Total"),
    )


# ------------------------------------------------------------------ B presence

INDEX, SUMMER_SHARE = "Student Presence Index", "Summer break (share of students)"
CENSUS = "Census resident population"
FLOOR = "If every student not living with parents leaves"
CEILING = "If only students in closed residence halls leave"
ESTIMATE = "95% interval of the estimate"
CENTRAL = "Estimate from travel records"
NO_ESTIMATE = "none (COVID-19)"
COVID_LABELS = {"normal": "Normal", "onset": "COVID-19 onset: state of emergency",
                "lockdown": "COVID-19 lockdown: students away",
                "remote_year": "COVID-19, 2020–21: remote or hybrid teaching"}


def presence_data() -> pl.DataFrame:
    return read("student_presence_weekly.csv").with_columns(
        (pl.col("week_start") + pl.duration(days=7)).alias("week_end"),
        pl.col("covid_period").replace_strict(COVID_LABELS).alias("covid_label"),
    )


def covid_bands(t: dict, height: int):
    """The lockdown and the 2020-21 academic year as labelled gray bands."""
    bands = pl.DataFrame({
        "start": [(COVID_ONSET - timedelta(days=COVID_ONSET.weekday())).isoformat(),
                  (COVID_END + timedelta(days=1)).isoformat()],
        "end": [COVID_END.isoformat(), COVID_YEAR_END.isoformat()],
        "label": ["COVID-19: onset and lockdown, then the 2020–21 academic year", ""],
        "opacity": [0.9, 0.45],
    })
    rect = alt.Chart(bands).mark_rect(color=t["neutral"]).encode(
        x="start:T", x2="end:T", y=alt.value(0), y2=alt.value(height),
        opacity=alt.Opacity("opacity:Q", scale=None, legend=None),
    )
    text = alt.Chart(bands).mark_text(align="left", baseline="top", dx=3, dy=-14, fontSize=10, color=t["muted"]).encode(
        x="start:T", y=alt.value(0), text="label:N"
    )
    return rect + text


def presence_chart(t: dict) -> alt.TopLevelMixin:
    df = iso(presence_data(), "week_start", "week_end")
    height = 240
    identity = alt.Scale(domain=[INDEX, SUMMER_SHARE], range=[t["series1"], t["series2"]])
    summer = alt.Chart(df).transform_calculate(kind=json.dumps(SUMMER_SHARE)).mark_rect(clip=True).encode(
        x="week_start:T", x2="week_end:T", y=alt.value(0), y2=alt.value(height),
        color=alt.Color("kind:N", title=None, scale=identity),
        opacity=alt.Opacity("summer_break_share:Q", scale=alt.Scale(domain=[0, 1], range=[0, 0.22]), legend=None),
    )
    line = alt.Chart(df).transform_calculate(kind=json.dumps(INDEX)).mark_line(
        strokeWidth=2, strokeJoin="round", strokeCap="round", clip=True).encode(
        x=alt.X("week_start:T", title=None, axis=YEAR_AXIS, scale=STUDY_X),
        y=alt.Y("presence_index:Q", title="Share of students in session", scale=alt.Scale(domain=[0, 1]),
                axis=alt.Axis(format=".0%", tickCount=5, domain=False, ticks=False)),
        color=alt.Color("kind:N", title=None, scale=identity),
    )
    columns, rule, hover = crosshair(df, "hover_presence", [
        WEEK_TOOLTIP,
        alt.Tooltip("presence_index:Q", title=INDEX, format=".2f"),
        alt.Tooltip("summer_break_share:Q", title="Share on summer break", format=".0%"),
        alt.Tooltip("students_in_session:Q", title="Students in session", format=",.0f"),
        alt.Tooltip("covid_label:N", title="Period"),
    ], t, height, STUDY_X)
    dot = alt.Chart(df).mark_circle(size=70, color=t["series1"], stroke=t["surface"], strokeWidth=2, opacity=1).encode(
        x="week_start:T", y="presence_index:Q").transform_filter(hover)
    return alt.layer(summer, covid_bands(t, height), columns, line, rule, dot).properties(
        width=WIDTH - 110, height=height)


def presence_table() -> pl.DataFrame:
    return presence_data().select(
        pl.col("week_start").alias("Week of"), pl.col("presence_index").alias(INDEX),
        pl.col("summer_break_share").alias("Share on summer break"),
        pl.col("students_in_session").cast(pl.Int64).alias("Students in session"),
        pl.col("covid_label").alias("Period"),
    )


EXCLUDED_YEARS = {"2014-15": "starts in late December", "2019-20": "COVID-19 lockdown",
                  "2020-21": "remote or hybrid teaching", "2026-27": "not over yet"}


def typical_year_data() -> pl.DataFrame:
    df = presence_data().with_columns(academic_year_columns())
    shown = df.filter(~pl.col("academic_year").is_in(list(EXCLUDED_YEARS)))
    highlight = shown["academic_year"].max()
    return shown.with_columns(
        (pl.col("academic_year") == highlight).alias("highlight"),
        pl.col("academic_year").str.replace("-", "–").alias("year_label"),
    ).sort("academic_year", "week_start")


def typical_year_chart(t: dict) -> alt.TopLevelMixin:
    df = iso(typical_year_data(), "week_start", "ref_start", "ref_end").select(
        "year_label", "week_start", "ref_start", "presence_index", "highlight")
    latest = df.filter(pl.col("highlight"))["year_label"][0]
    x = alt.X("ref_start:T", title=None, scale=alt.Scale(domain=REFERENCE_YEAR), axis=month_axis())
    y = alt.Y("presence_index:Q", title="Share of students in session", scale=alt.Scale(domain=[0, 1]),
              axis=alt.Axis(format=".0%", tickCount=5, domain=False, ticks=False))
    hover = alt.selection_point(name="hover_year", on="pointerover", nearest=True, fields=["year_label"],
                                empty=False, clear="pointerout")
    others = alt.Chart(df).transform_filter(~alt.datum.highlight).mark_line(
        strokeJoin="round", strokeCap="round").encode(
        x=x, y=y, detail="year_label:N",
        color=alt.condition(hover, alt.value(t["ink2"]), alt.value(t["axis"])),
        strokeWidth=alt.condition(hover, alt.value(2), alt.value(1.25)),
    )
    current = alt.Chart(df).transform_filter(alt.datum.highlight).mark_line(
        strokeWidth=2, strokeJoin="round", strokeCap="round", color=t["series1"]).encode(x=x, y=y)
    points = alt.Chart(df).mark_point(opacity=0, size=200).encode(
        x=x, y=y,
        tooltip=[alt.Tooltip("year_label:N", title="Academic year"), WEEK_TOOLTIP,
                 alt.Tooltip("presence_index:Q", title=INDEX, format=".2f")],
    ).add_params(hover)
    end = df.filter(pl.col("highlight")).tail(1)
    label = alt.Chart(end).mark_text(align="left", dx=6, fontSize=11, color=t["ink2"]).encode(
        x="ref_start:T", y="presence_index:Q", text=alt.value(latest))
    legend_rows = pl.DataFrame({"kind": [latest, "Other years"]})
    legend = alt.Chart(legend_rows).mark_line().encode(
        color=alt.Color("kind:N", title=None, scale=alt.Scale(domain=legend_rows["kind"].to_list(),
                                                              range=[t["series1"], t["axis"]])))
    return alt.layer(others, current, points, label, legend).properties(width=WIDTH - 140, height=240)


def typical_year_table() -> pl.DataFrame:
    df = presence_data().with_columns(academic_year_columns())
    return (
        df.group_by("academic_year")
        .agg(pl.col("presence_index").mean().round(3).alias("Average index"),
             (pl.col("presence_index") >= 0.9).sum().alias("Weeks at 90% or more"),
             (pl.col("presence_index") <= 0.1).sum().alias("Weeks at 10% or less"),
             pl.len().alias("Weeks"))
        .with_columns(pl.col("academic_year").replace_strict(EXCLUDED_YEARS, default="shown").alias("In the chart"))
        .sort("academic_year")
        .rename({"academic_year": "Academic year"})
    )


# ------------------------------------------------------------------ B the index, worked through

INDEX_EXAMPLE_WEEK = date(2025, 3, 10)  # spring break at some of the largest universities and not at others
INDEX_EXAMPLE_ROWS = 10  # the largest institutions one by one; the others together
WEEK_IN, WEEK_OUT = "In session that week", "Out of session that week"


def index_function_data() -> pl.DataFrame:
    """The example week at the largest institutions, the others together: in-person students, students in
    session (in-person students times the share of the week in session) and students out of session."""
    week = read("student_presence_by_institution.csv").filter(pl.col("week_start") == INDEX_EXAMPLE_WEEK)
    top = week.sort("in_person", "name", descending=[True, False]).head(INDEX_EXAMPLE_ROWS)
    rest = week.join(top.select("unitid"), on="unitid", how="anti")
    rows = pl.concat([
        top.select(pl.col("name").replace(SHORT_NAMES), pl.col("in_person").cast(pl.Float64), "students_in_session"),
        pl.DataFrame({"name": [f"{rest.height} other institutions"], "in_person": [float(rest["in_person"].sum())],
                      "students_in_session": [rest["students_in_session"].sum()]}),
    ])
    return rows.with_columns(
        pl.int_range(pl.len()).alias("order"),
        (pl.col("in_person") - pl.col("students_in_session")).alias("students_out"),
        (pl.col("students_in_session") / pl.col("in_person")).alias("session_share"))


def index_function_chart(t: dict) -> alt.TopLevelMixin:
    df = index_function_data()
    total, present = df["in_person"].sum(), df["students_in_session"].sum()
    width = WIDTH - 230
    lines = [("Student Presence Index = Σ (in-person students × share of the week in session) ÷ Σ in-person "
              "students", 0, 15, 700),
             (f"Week of {INDEX_EXAMPLE_WEEK:%B} {INDEX_EXAMPLE_WEEK.day}, {INDEX_EXAMPLE_WEEK.year}: "
              f"{present:,.0f} of {total:,.0f} in-person students in session, so the index is {present / total:.2f}",
              26, 13, 400)]
    formula = alt.layer(*[
        alt.Chart(pl.DataFrame({"text": [text]})).mark_text(
            align="left", baseline="top", color=t["ink"], fontSize=size, fontWeight=weight).encode(
            x=alt.value(-220), y=alt.value(y), text="text:N")
        for text, y, size, weight in lines]).properties(width=width, height=44)

    long = df.unpivot(index=["name", "order", "in_person", "session_share"],
                      on=["students_in_session", "students_out"], variable_name="part", value_name="students") \
        .with_columns(pl.col("part").replace_strict({"students_in_session": WEEK_IN, "students_out": WEEK_OUT}),
                      (pl.col("part") == "students_out").cast(pl.Int64).alias("part_order"))
    y = alt.Y("name:N", sort=df["name"].to_list(), title=None,
              axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=210,
                            minExtent=220, maxExtent=220))
    x = alt.X("students:Q", title="In-person students", stack="zero",
              axis=alt.Axis(labelExpr=COMPACT, tickCount=5))
    color = alt.Color("part:N", title=None, sort=[WEEK_IN, WEEK_OUT],
                      scale=alt.Scale(domain=[WEEK_IN, WEEK_OUT], range=[t["series1"], t["neutral"]]),
                      legend=alt.Legend(orient="top", direction="horizontal"))
    bars = alt.Chart(long).mark_bar(height=14, stroke=t["surface"], strokeWidth=2).encode(
        x=x, y=y, color=color, order=alt.Order("part_order:Q"),
        tooltip=[alt.Tooltip("name:N", title="Institution"), alt.Tooltip("part:N", title="Students"),
                 alt.Tooltip("students:Q", title="Number", format=",.0f"),
                 alt.Tooltip("session_share:Q", title="Share of the week in session", format=".0%")])
    shares = alt.Chart(df).mark_text(align="left", dx=6, fontSize=11, color=t["ink2"]).encode(
        x=alt.X("in_person:Q"), y=y, text=alt.Text("session_share:Q", format=".0%"))
    breakdown = alt.layer(bars, shares).properties(
        width=width, height=alt.Step(20),
        title=alt.Title("Each institution: in-person students, and the share of the week in session", fontSize=12,
                        fontWeight=600, color=t["ink"], anchor="start", offset=10))

    year = iso(presence_data().with_columns(academic_year_columns())
               .filter(pl.col("fy") == fall_year(pl.lit(INDEX_EXAMPLE_WEEK))), "week_start")
    example = year.filter(pl.col("week_start") == INDEX_EXAMPLE_WEEK.isoformat())
    tx = alt.X("week_start:T", title=None, axis=month_axis())
    ty = alt.Y("presence_index:Q", title=None, scale=alt.Scale(domain=[0, 1]),
               axis=alt.Axis(tickCount=5, domain=False, ticks=False, minExtent=220, maxExtent=220))
    line = alt.Chart(year).mark_line(color=t["series1"], strokeWidth=2, strokeJoin="round").encode(
        x=tx, y=ty, tooltip=[alt.Tooltip("week_start:T", title="Week of", format="%b %-d, %Y"),
                             alt.Tooltip("presence_index:Q", title=INDEX, format=".2f")])
    dot = alt.Chart(example).mark_circle(size=90, color=t["series1"], stroke=t["surface"], strokeWidth=2,
                                         opacity=1).encode(x=tx, y=ty)
    label = alt.Chart(example).mark_text(align="left", dx=10, dy=12, fontSize=11, fontWeight=600,
                                         color=t["ink"]).encode(
        x=tx, y=ty, text=alt.Text("presence_index:Q", format=".2f"))
    name = year["academic_year"][0].replace("-", "–")
    through_year = alt.layer(line, dot, label).properties(
        width=width, height=150,
        title=alt.Title(f"The index every week of the {name} academic year", fontSize=12, fontWeight=600,
                        color=t["ink"], anchor="start", offset=10))
    return alt.vconcat(formula, breakdown, through_year, spacing=22).resolve_scale(color="independent")


def index_function_table() -> pl.DataFrame:
    return index_function_data().select(
        pl.col("name").alias("Institution"), pl.col("in_person").cast(pl.Int64).alias("In-person students"),
        pl.col("session_share").round(3).alias("Share of the week in session"),
        pl.col("students_in_session").round(0).cast(pl.Int64).alias("Students in session"))


def away_data() -> pl.DataFrame:
    """The weekly range of students away and of the population, with the population model's estimate and its
    95% interval inside it."""
    estimate = read("population_estimate.csv", infer_schema_length=None).select(
        "week_start", *[pl.col(f"{c}{end}").alias(f"est_{c}{end}") for c in ("students_away", "population")
                        for end in ("", "_low", "_high")])
    def central_and_interval(c: str) -> pl.Expr:
        number = lambda col: pl.col(col).map_elements("{:,}".format, return_dtype=pl.Utf8)  # noqa: E731
        return pl.concat_str(number(c), pl.lit(" ("), number(f"{c}_low"), pl.lit("–"), number(f"{c}_high"),
                             pl.lit(")")).fill_null(NO_ESTIMATE)
    missing = pl.col("est_population").is_null()
    return read("students_away_weekly.csv").join(estimate, on="week_start", how="left").sort("week_start").with_columns(
        (pl.col("week_start") + pl.duration(days=7)).alias("week_end"),
        central_and_interval("est_population").alias("est_population_text"),
        central_and_interval("est_students_away").alias("est_away_text"),
        # Runs of weeks with an estimate, so the central line breaks over the COVID-19 weeks.
        (missing != missing.shift()).fill_null(True).cum_sum().alias("est_run"))


def estimate_band(chart: alt.Chart, t: dict, x, scale: alt.Scale, axis: alt.Axis) -> alt.Chart:
    """The population model's 95% interval: a darker band inside the possible range, with its own legend.
    Weeks without an estimate (the COVID-19 period) leave a gap."""
    return chart.transform_calculate(kind=json.dumps(ESTIMATE)).mark_area(opacity=0.45, clip=True).encode(
        x=x, y=alt.Y("est_population_low:Q", title=None, scale=scale, axis=axis), y2="est_population_high:Q",
        fill=alt.Fill("kind:N", title=None, scale=alt.Scale(domain=[ESTIMATE], range=[t["series2"]]),
                      legend=alt.Legend(symbolOpacity=0.45, symbolType="square")))


def estimate_line(chart: alt.Chart, t: dict, x, scale: alt.Scale, axis: alt.Axis) -> alt.Chart:
    """The population model's central estimate: a line in ink inside its band, with its own legend."""
    return chart.transform_calculate(kind=json.dumps(CENTRAL)).mark_line(
        strokeWidth=1.5, color=t["ink2"], strokeJoin="round", clip=True).encode(
        x=x, y=alt.Y("est_population:Q", title=None, scale=scale, axis=axis), detail="est_run:N",
        strokeDash=alt.StrokeDash("kind:N", title=None, scale=alt.Scale(domain=[CENTRAL], range=[[1, 0]]),
                                  legend=alt.Legend(symbolType="stroke", symbolStrokeColor=t["ink2"],
                                                    symbolStrokeWidth=2)))


ESTIMATE_TOOLTIP = [alt.Tooltip("est_population_text:N", title="Estimated population (95% interval)"),
                    alt.Tooltip("est_away_text:N", title="Estimated students away (95% interval)")]


def population_chart(t: dict) -> alt.TopLevelMixin:
    df = iso(away_data(), "week_start", "week_end").select(
        "week_start", "week_end", "census_population", "min_effective_population", "max_effective_population",
        "min_students_away", "max_students_away", "presence_index", "population_extrapolated",
        "est_population", "est_population_low", "est_population_high", "est_run", "est_population_text",
        "est_away_text")
    height = 260
    identity = alt.Scale(domain=[CENSUS, CEILING, FLOOR], range=[t["series1"], t["series3"], t["series2"]])
    y_axis = alt.Axis(labelExpr=COMPACT, tickCount=5, domain=False, ticks=False, title="People")
    y_scale = alt.Scale(zero=False)
    x = alt.X("week_start:T", title=None, axis=YEAR_AXIS, scale=STUDY_X)
    band = alt.Chart(df).mark_area(color=t["series2"], opacity=0.10, clip=True).encode(
        x=x, y=alt.Y("min_effective_population:Q", title=None, scale=y_scale, axis=y_axis),
        y2="max_effective_population:Q",
    )
    estimate = estimate_band(alt.Chart(df), t, x, y_scale, y_axis)
    central = estimate_line(alt.Chart(df), t, x, y_scale, y_axis)
    series = {"census_population": CENSUS, "max_effective_population": CEILING, "min_effective_population": FLOOR}
    long = df.unpivot(index=["week_start"], on=list(series), variable_name="series", value_name="population") \
        .with_columns(pl.col("series").replace_strict(series))
    lines = alt.Chart(long).mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round", clip=True).encode(
        x="week_start:T", y="population:Q",
        color=alt.Color("series:N", title=None, scale=identity, legend=alt.Legend(columns=1)), detail="series:N")
    held = df.filter(pl.col("population_extrapolated"))
    latest_estimate = read("population_annual.csv")["year"].max()
    held_band = alt.Chart(pl.DataFrame({"start": [held["week_start"].min()], "end": [held["week_end"].max()],
                                        "label": ["Census held at the latest estimate"]})).mark_rect(
        color=t["neutral"], opacity=0.45, clip=True).encode(
        x="start:T", x2="end:T", y=alt.value(0), y2=alt.value(height))
    held_text = alt.Chart(pl.DataFrame({"end": ["2026-12-31"],
                                        "label": [f"Census held at the July {latest_estimate} estimate"]})).mark_text(
        align="right", baseline="top", dy=-14, fontSize=10, color=t["muted"]).encode(
        x="end:T", y=alt.value(0), text="label:N")
    columns, rule, hover = crosshair(df, "hover_population", [
        WEEK_TOOLTIP,
        alt.Tooltip("census_population:Q", title=CENSUS, format=",.0f"),
        alt.Tooltip("max_effective_population:Q", title="Highest possible population", format=",.0f"),
        alt.Tooltip("min_effective_population:Q", title="Lowest possible population", format=",.0f"),
        alt.Tooltip("min_students_away:Q", title="Fewest resident students away", format=",.0f"),
        alt.Tooltip("max_students_away:Q", title="Most resident students away", format=",.0f"),
        *ESTIMATE_TOOLTIP,
        alt.Tooltip("presence_index:Q", title=INDEX, format=".2f"),
    ], t, height, STUDY_X)
    return alt.layer(held_band, held_text, band, estimate, columns, lines, central, rule).properties(
        width=WIDTH - 110, height=height)


def population_table() -> pl.DataFrame:
    return (
        away_data().group_by(pl.col("week_start").dt.year().alias("Year"))
        .agg(pl.col("census_population").mean().round(0).cast(pl.Int64).alias("Census population (average)"),
             pl.col("min_students_away").max().cast(pl.Int64)
             .alias("Students away in the emptiest week: fewest possible"),
             pl.col("est_students_away").max().cast(pl.Int64).alias("Estimate"),
             pl.col("est_students_away_low").max().cast(pl.Int64).alias("Estimate, 95% low"),
             pl.col("est_students_away_high").max().cast(pl.Int64).alias("Estimate, 95% high"),
             pl.col("max_students_away").max().cast(pl.Int64).alias("Most possible"),
             pl.col("est_population").min().cast(pl.Int64).alias("Lowest estimated population"),
             pl.col("min_effective_population").min().cast(pl.Int64).alias("Lowest possible population"))
        .sort("Year")
    )


def estimate_note() -> str:
    shares = read("joint_population_shares.csv").filter(
        (pl.col("signals") == "subway and bikes") & (pl.col("weather_model") == jp.NO_MODEL))
    factor = wr.weekend_factor()[0]
    share = lambda part: f"{shares.filter(pl.col('parameter') == f'share_{part}')['estimate'].item() / factor:.0%}"  # noqa: E731
    return ("The dark line is the population model's estimate and the darker band its 95% interval. On weekdays, "
            "subway stations and Bluebikes stations with more student riders lose more trips when students are out "
            "of session; on weekends, when there are no classes, only when students have left. Students are a "
            "larger share of weekend riders than of weekday riders (Bluebikes riders' ages), which the estimate "
            f"corrects for: about {share('summer')} of students out of session leave in summer and "
            f"{share('breaks')} on other breaks. The lower line, every student not living with their parents "
            "leaving, is the most there could be. Not estimated in the COVID-19 period.")


def away_note() -> str:
    ev = read("presence_evaluation.csv")
    get = lambda subset, metric: ev.filter((pl.col("subset") == subset) & (pl.col("metric") == metric))["value"][0]  # noqa: E731
    acs = ev.filter(pl.col("check") == "living_arrangements")["subset"].str.extract(r"ACS (\d+)").drop_nulls()[0]
    total = get(f"study area, ACS {acs}", "college_students")
    share = lambda col: get(f"study area, ACS {acs}", col) / total  # noqa: E731
    return (f"Where resident college students live (ACS 5-year estimate ending {acs}): {share('in_university_housing'):.0%} "
            f"in university housing, {share('with_parents'):.0%} with their parents, {share('elsewhere'):.0%} elsewhere, "
            "mostly renting. Residence hall closures are known for the largest universities; halls without a recorded "
            "policy count as open outside summer.")


def dorm_bound_note() -> str:
    ev = read("presence_evaluation.csv")
    get = lambda town, metric: ev.filter(  # noqa: E731
        pl.col("subset").str.starts_with(town) & (pl.col("metric") == metric)).row(0, named=True)
    cambridge, boston_min, boston_max = (get("Cambridge", "min_share_away"), get("Boston", "min_share_away"),
                                         get("Boston", "max_share_away"))
    return (f"For a sense of scale ({cambridge['subset'].split(', ')[1].replace('-', '–')}): in Cambridge, "
            f"dormitory residents (who almost all leave in summer) were {cambridge['value']:.0%} of resident college "
            f"students. In Boston, students in university housing were {boston_min['value']:.0%}, and leaving out "
            f"students who live with their parents, at most {boston_max['value']:.0%} could leave.")


def housing_note() -> str:
    ev = read("presence_evaluation.csv")
    beds = ev.filter(pl.col("metric") == "housing_beds")
    share = ev.filter(pl.col("metric") == "housing_beds_share_of_resident_students")
    return (f"Across the study area, universities report {beds['value'][0]:,.0f} beds in university housing "
            f"({beds['subset'][0].split(', ')[1].replace('-', '–')}), {share['value'][0]:.0%} of resident college "
            "students; beds are capacity, not occupancy.")


# ------------------------------------------------------------------ C activity vs the index

RATIO_YEARS = (2019, 2025)  # the last full year before COVID-19 and the latest full year
SOURCES = {"Bluebikes": ("bluebikes_weekly_by_campus_zone.csv", "trips", ("trip", "trips")),
           "MBTA": ("mbta_weekly_by_campus_zone.csv", "entries", ("entry", "entries"))}


def evaluation() -> pl.DataFrame:
    return read("presence_evaluation.csv")


def correlation(source: str, subset: str) -> float | None:
    rows = evaluation().filter((pl.col("check") == "campus_share") & (pl.col("subset") == f"{source}, {subset}")
                               & (pl.col("metric") == "corr_log_ratio_vs_index"))
    return rows["value"][0] if len(rows) else None


def ratio_data(source: str) -> pl.DataFrame:
    """Weekly campus-to-away ratio (the evaluation's own measure) next to the presence index."""
    file, value, _ = SOURCES[source]
    ratio = ev.campus_ratio(read(file), value)
    return (
        ratio.with_columns(pl.col("log_ratio").exp().alias("ratio"))
        .join(presence_data().select("week_start", "week_end", "presence_index", "covid_period"), on="week_start")
        .filter(pl.col("week_start").dt.year().is_in(RATIO_YEARS))
        .with_columns(pl.col("week_start").dt.year().alias("year"))
        .sort("week_start")
    )


def ratio_chart_for(source: str):
    def chart(t: dict) -> alt.TopLevelMixin:
        df = iso(ratio_data(source), "week_start", "week_end")
        _, _, (one, many) = SOURCES[source]
        ratio_label = f"Campus {many} per away {one}"
        columns_by_year = []
        for year in RATIO_YEARS:
            sub = df.filter(pl.col("year") == year)
            r = correlation(source, str(year))
            x = alt.X("week_start:T", title=None, axis=alt.Axis(format="%b", tickCount="month", labelAlign="left"))
            tooltip = [WEEK_TOOLTIP, alt.Tooltip("ratio:Q", title=ratio_label, format=".3f"),
                       alt.Tooltip("presence_index:Q", title=INDEX, format=".2f")]
            panels = []
            for field, label, color, fmt, height in (
                ("ratio", f"Campus {many} ÷ away", t["series1"], ".2f", 150),
                ("presence_index", "In session", t["ink2"], ".0%", 90),
            ):
                cols, rule, hover = crosshair(sub, f"hover_{source}_{year}_{field}", tooltip, t, height)
                scale = alt.Scale(domain=[0, 1]) if field == "presence_index" else alt.Scale(zero=False)
                line = alt.Chart(sub).mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round", color=color).encode(
                    x=x, y=alt.Y(f"{field}:Q", title=label, scale=scale,
                                 axis=alt.Axis(format=fmt, tickCount=3, domain=False, ticks=False, minExtent=36,
                                               titleLimit=height + 20, labelFlush=True)))
                panels.append(alt.layer(cols.encode(x=x), line, rule).properties(width=290, height=height))
            title = f"{year}: correlation {r:.2f}" if r is not None else str(year)
            columns_by_year.append(alt.vconcat(*panels, spacing=8).properties(
                title=alt.Title(title, fontSize=12, fontWeight=600, color=t["ink"])))
        return alt.hconcat(*columns_by_year, spacing=28)
    return chart


def ratio_table_for(source: str):
    def table() -> pl.DataFrame:
        _, _, (one, many) = SOURCES[source]
        return ratio_data(source).select(
            pl.col("week_start").alias("Week of"), pl.col("ratio").round(3).alias(f"Campus {many} per away {one}"),
            pl.col("presence_index").alias(INDEX))
    return table


def correlation_data() -> pl.DataFrame:
    rows = evaluation().filter((pl.col("check") == "campus_share") & (pl.col("metric") == "corr_log_ratio_vs_index"))
    return (
        rows.with_columns(pl.col("subset").str.split(", ").alias("parts"))
        .with_columns(pl.col("parts").list.get(0).alias("source"), pl.col("parts").list.get(1).alias("period"))
        .filter(pl.col("period").str.contains(r"^\d{4}$"))
        .select("source", pl.col("period").cast(pl.Int64).alias("year"), pl.col("value").alias("r"),
                pl.col("n").alias("weeks"))
        .sort("source", "year")
    )


def correlation_chart(t: dict) -> alt.TopLevelMixin:
    df = correlation_data()
    years = list(range(df["year"].min(), df["year"].max() + 1))
    missing = sorted(set(years) - set(df["year"]))
    # Lines break at years without a value, so separate runs of consecutive years are drawn apart.
    df = df.with_columns((pl.col("year").diff().fill_null(1) != 1).cum_sum().over("source").alias("run"))
    identity = alt.Scale(domain=list(SOURCES), range=[t["series1"], t["series2"]])
    x = alt.X("year:O", title=None, scale=alt.Scale(domain=years),
              axis=alt.Axis(labelAngle=0, ticks=False, domainColor=t["axis"]))
    y = alt.Y("r:Q", title="Correlation within the year", scale=alt.Scale(domain=[-0.4, 1]),
              axis=alt.Axis(format=".1f", tickCount=7, domain=False, ticks=False))
    tooltip = [alt.Tooltip("source:N", title="Source"), alt.Tooltip("year:O", title="Year"),
               alt.Tooltip("r:Q", title="Correlation", format=".2f"), alt.Tooltip("weeks:Q", title="Weeks")]
    zero = alt.Chart(pl.DataFrame({"r": [0.0]})).mark_rule(color=t["axis"], strokeWidth=1).encode(y="r:Q")
    lines = alt.Chart(df).mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round").encode(
        x=x, y=y, color=alt.Color("source:N", title=None, scale=identity), detail="run:N")
    gap_text = alt.Chart(pl.DataFrame({"year": missing, "label": ["too few weeks"] * len(missing)})).mark_text(
        angle=270, fontSize=10, color=t["muted"]).encode(x=x, y=alt.value(110), text="label:N")
    dots = alt.Chart(df).mark_circle(size=70, stroke=t["surface"], strokeWidth=2, opacity=1).encode(
        x=x, y=y, color=alt.Color("source:N", title=None, scale=identity), tooltip=tooltip)
    hits = alt.Chart(df).mark_circle(size=600, opacity=0).encode(x=x, y=y, tooltip=tooltip)
    ends = df.group_by("source").agg(pl.all().sort_by("year").last())
    labels = alt.Chart(ends).mark_text(align="left", dx=8, fontSize=11, color=t["ink2"]).encode(
        x=x, y=y, text="source:N")
    return alt.layer(zero, lines, dots, hits, labels, gap_text).properties(width=WIDTH - 160, height=220)


def correlation_table() -> pl.DataFrame:
    return correlation_data().rename({"source": "Source", "year": "Year", "r": "Correlation", "weeks": "Weeks"})


BREAK_ORDER = ["winter", "spring", "thanksgiving"]
BREAK_LABELS = {"winter": "Winter break", "spring": "Spring break", "thanksgiving": "Thanksgiving"}


def dip_data() -> pl.DataFrame:
    dips = ev.break_dips(
        read("bluebikes_weekly_by_institution.csv", schema_overrides={"campus_unitid": pl.Utf8}),
        read("bluebikes_weekly_by_campus_zone.csv"),
        ev.verified_weeks(read("academic_weekly.csv", schema_overrides={"unitid": pl.Utf8}),
                          read("academic_calendar.csv", schema_overrides={"unitid": pl.Utf8})),
        read("student_presence_weekly.csv"),
    )
    return dips.with_columns(
        pl.col("break").replace_strict(BREAK_LABELS).alias("break_label"),
        pl.col("institution").replace(SHORT_NAMES).alias("university"),
    ).sort("institution", "week_start")


def dip_chart(t: dict) -> alt.TopLevelMixin:
    df = iso(dip_data(), "week_start")
    present = set(df["institution"])
    order = [SHORT_NAMES.get(n, n) for n in calendar_order() if n in present]
    # Ten-point steps around the data, always showing -100% to +30%.
    low = min(-100, math.floor(df["change_pct"].min() / 10) * 10)
    high = max(30, math.ceil(df["change_pct"].max() / 10) * 10)
    labels = [BREAK_LABELS[b] for b in BREAK_ORDER]
    identity = alt.Scale(domain=labels, range=[t["series1"], t["series2"], t["series3"]])
    y = alt.Y("university:N", sort=order, title=None,
              axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelFontWeight=600, labelPadding=8,
                            labelLimit=240))
    y_offset = alt.YOffset("break_label:N", sort=labels, scale=alt.Scale(paddingOuter=0.3))
    x = alt.X("change_pct:Q", title="Change in the university's campus share of Bluebikes trips (%)",
              scale=alt.Scale(domain=[low, high]),
              axis=alt.Axis(tickCount=7, grid=True, labelExpr="datum.value > 0 ? '+' + datum.value : datum.value"))
    color = alt.Color("break_label:N", title=None, scale=identity, sort=labels, legend=alt.Legend(symbolOpacity=1))
    each = alt.Chart(df).mark_circle(size=36, opacity=0.35).encode(
        x=x, y=y, yOffset=y_offset, color=color,
        tooltip=[alt.Tooltip("university:N", title="University"), alt.Tooltip("break_label:N", title="Break"),
                 alt.Tooltip("week_start:T", title="Week of", format="%b %d, %Y"),
                 alt.Tooltip("change_pct:Q", title="Change in campus share (%)", format="+.0f")])
    median = alt.Chart(df).transform_aggregate(
        median="median(change_pct)", n="count()", groupby=["university", "break_label"]
    ).mark_point(shape="diamond", size=150, filled=True, opacity=1, stroke=t["surface"], strokeWidth=2).encode(
        x="median:Q", y=y, yOffset=y_offset, color=color,
        tooltip=[alt.Tooltip("university:N", title="University"), alt.Tooltip("break_label:N", title="Break"),
                 alt.Tooltip("median:Q", title="Median change (%)", format="+.0f"),
                 alt.Tooltip("n:Q", title="Breaks")])
    zero = alt.Chart(pl.DataFrame({"x": [0]})).mark_rule(color=t["muted"], strokeWidth=1).encode(x="x:Q")
    return alt.layer(zero, each, median).properties(width=WIDTH - 220, height=alt.Step(18))


def dip_table() -> pl.DataFrame:
    return dip_data().select(
        pl.col("university").alias("University"), pl.col("break_label").alias("Break"),
        pl.col("week_start").alias("Week of"), pl.col("change_pct").round(1).alias("Change in campus share (%)"))


ZONE_ORDER = ["campus", "near", "away"]
ZONE_LABELS = {"campus": f"Campus (within {CAMPUS_M} m)", "near": f"Near ({CAMPUS_M} m to {NEAR_M / 1000:g} km)",
               "away": f"Away (over {NEAR_M / 1000:g} km)"}
MODES = {"log_bikes": "Bicycles", "log_vehicles": "Motor vehicles"}


def street_data() -> pl.DataFrame:
    counts = read("boston_street_counts.csv")
    names = counts.group_by("count_id").agg(pl.col("location_name").first())
    pairs = ev.street_count_pairs(counts).join(names, on="count_id", how="left")
    return (
        pairs.unpivot(index=["count_id", "location_name", "campus_zone", "year"], on=list(MODES),
                      variable_name="mode", value_name="log_ratio")
        .filter(pl.col("log_ratio").is_not_null() & pl.col("log_ratio").is_finite())
        .with_columns(pl.col("mode").replace_strict(MODES), pl.col("log_ratio").exp().alias("ratio"),
                      pl.col("campus_zone").replace_strict(ZONE_LABELS).alias("zone"))
        .sort("campus_zone", "count_id", "year", "mode")
    )


RATIO_LABEL = "(datum.value > 1 ? '+' : '') + format((datum.value - 1) * 100, '.0f') + '%'"


def street_chart(t: dict) -> alt.TopLevelMixin:
    df = street_data()
    zones = [ZONE_LABELS[z] for z in ZONE_ORDER]
    modes = list(MODES.values())
    identity = alt.Scale(domain=modes, range=[t["series1"], t["series2"]])
    y = alt.Y("zone:N", sort=zones, title=None,
              axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelFontWeight=600, labelPadding=8))
    y_offset = alt.YOffset("mode:N", sort=modes, scale=alt.Scale(paddingOuter=0.4))
    x = alt.X("ratio:Q", title="Change from June to September, same location and year",
              scale=alt.Scale(type="log", domain=[0.2, 8]),
              axis=alt.Axis(values=[0.25, 0.5, 1, 2, 4, 8], labelExpr=RATIO_LABEL, grid=True))
    color = alt.Color("mode:N", title=None, scale=identity, sort=modes, legend=alt.Legend(symbolOpacity=1))
    each = alt.Chart(df).mark_circle(size=36, opacity=0.35).encode(
        x=x, y=y, yOffset=y_offset, color=color,
        tooltip=[alt.Tooltip("location_name:N", title="Location"), alt.Tooltip("year:O", title="Year"),
                 alt.Tooltip("mode:N", title="Count"), alt.Tooltip("ratio:Q", title="September ÷ June", format=".2f")])
    median = alt.Chart(df).transform_aggregate(
        median="median(ratio)", n="count()", groupby=["zone", "mode"]
    ).mark_point(shape="diamond", size=150, filled=True, opacity=1, stroke=t["surface"], strokeWidth=2).encode(
        x="median:Q", y=y, yOffset=y_offset, color=color,
        tooltip=[alt.Tooltip("zone:N", title="Zone"), alt.Tooltip("mode:N", title="Count"),
                 alt.Tooltip("median:Q", title="Median September ÷ June", format=".2f"),
                 alt.Tooltip("n:Q", title="Location-years")])
    one = alt.Chart(pl.DataFrame({"x": [1.0]})).mark_rule(color=t["muted"], strokeWidth=1).encode(x="x:Q")
    return alt.layer(one, each, median).properties(width=WIDTH - 220, height=alt.Step(22))


def street_table() -> pl.DataFrame:
    return street_data().select(
        pl.col("location_name").alias("Location"), pl.col("zone").alias("Zone"), pl.col("year").alias("Year"),
        pl.col("mode").alias("Count"), ((pl.col("ratio") - 1) * 100).round(1).alias("Change, June to September (%)"))


def correlation_note() -> str:
    rows = evaluation().filter((pl.col("check") == "campus_share") & (pl.col("metric") == "median_within_year_corr"))
    values = dict(zip(rows["subset"], rows["value"]))
    b, m = values.get("Bluebikes, normal years"), values.get("MBTA, normal years")
    years = correlation_data()["year"]
    missing = sorted(set(range(years.min(), years.max() + 1)) - set(years))
    gap = f" ({', '.join(map(str, missing))})" if missing else ""
    return (f"Median correlation within a year: Bluebikes {b:.2f}, MBTA {m:.2f}. Years with fewer than 20 "
            f"comparable normal weeks are left out{gap}.")


def dip_note() -> str:
    row = evaluation().filter(pl.col("metric") == "share_of_breaks_with_a_drop")
    return (f"In {row['value'][0]:.0%} of {row['n'][0]} break weeks the university's campus share of study-area "
            "trips fell, compared with full in-session weeks within three weeks of the break. Only academic "
            "years with no estimated term or break date are used.")


# ------------------------------------------------------------------ D map

MAP_WIDTH = WIDTH
FRAME_PAD_M = 500
ZONE_OPACITY = 0.45
# Bluebikes renumbered its stations in 2023, so one dock can have an old and a new ID; records this close
# together are one station on the map.
SAME_STATION_M = 10
# Town names sit inside their town, clear of the campus labels, the campus zones and each other, where they
# cover the fewest stations (Cambridge, Somerville and Everett have no empty spot large enough); they are
# drawn under the stations. (latitude, longitude)
TOWN_LABEL_AT = {
    "Arlington": (42.4193, -71.1771), "Belmont": (42.3964, -71.1787), "Boston": (42.314, -71.0795),
    "Brookline": (42.3231, -71.1461), "Cambridge": (42.3861, -71.1523), "Chelsea": (42.3861, -71.0361),
    "Dedham": (42.2486, -71.1818), "Everett": (42.4159, -71.0377), "Lynn": (42.4811, -70.9649),
    "Malden": (42.4308, -71.064), "Medford": (42.4319, -71.126), "Melrose": (42.4571, -71.0594),
    "Milton": (42.2475, -71.0966), "Needham": (42.2853, -71.236), "Newton": (42.3266, -71.2096),
    "Quincy": (42.2647, -71.0036), "Revere": (42.4205, -71.0098), "Saugus": (42.4685, -71.0206),
    "Somerville": (42.3964, -71.0873), "Waltham": (42.3976, -71.2375), "Watertown Town": (42.3735, -71.1771),
    "Winthrop Town": (42.3747, -70.9897),
}
# Short labels for some of the largest institutions' main campuses (the others are in the tooltips and
# the table): (label, align, dx, dy).
CAMPUS_LABELS = {
    "164988": ("BU", "right", -6, 0), "167358": ("Northeastern", "left", 6, 4),
    "166027": ("Harvard", "right", -6, -2), "166683": ("MIT", "left", 6, 0),
    "166638": ("UMass Boston", "left", 6, 0), "164924": ("Boston College", "left", 6, 8),
    "168148": ("Tufts", "left", 6, 0), "165015": ("Brandeis", "left", 6, 0), "164739": ("Bentley", "left", 6, 0),
    "166391": ("Lasell", "left", 6, 0), "166948": ("Mount Ida", "left", 6, 0), "165529": ("Curry", "left", 6, 0),
    "167525": ("Quincy College", "left", 6, 0),
}


def d3_orient(geometry):
    """Clockwise outer rings, as d3-geo (used by Vega) expects; GeoJSON's counter-clockwise rings would be
    drawn as the whole globe minus the shape."""
    from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
    from shapely.geometry.polygon import orient

    if isinstance(geometry, Polygon):
        return orient(geometry, sign=-1.0)
    if isinstance(geometry, MultiPolygon):
        return MultiPolygon([orient(g, sign=-1.0) for g in geometry.geoms])
    if isinstance(geometry, GeometryCollection):
        polygons = [g for g in geometry.geoms if isinstance(g, (Polygon, MultiPolygon))]
        return d3_orient(MultiPolygon([q for g in polygons for q in getattr(g, "geoms", [g])]))
    return geometry


def rounded(geometry, digits: int = 5):
    """GeoJSON geometry with coordinates rounded (about 1 m), to keep the page small."""
    geometry = d3_orient(geometry)
    def walk(c):
        return [walk(x) for x in c] if isinstance(c, (list, tuple)) and c and isinstance(c[0], (list, tuple)) \
            else [round(c[0], digits), round(c[1], digits)]
    g = geometry.__geo_interface__
    return {"type": g["type"], "coordinates": walk(g["coordinates"])}


@functools.lru_cache(maxsize=1)
def map_layers() -> dict:
    """Town outlines, campus-zone areas, town labels and the map extent (the whole study area), as GeoJSON
    features, with the extent's height-to-width ratio as drawn (computed once)."""
    import geopandas as gpd
    from shapely.geometry import box

    towns = load_towns().to_crs(MA_CRS)
    study = towns[towns["municipality"].isin(STUDY_AREA)]
    campuses = read("campus_points.csv", schema_overrides={"unitid": pl.Utf8})
    major = campuses.filter(pl.col("major"))
    points = gpd.GeoSeries(gpd.points_from_xy(major["lng"].to_list(), major["lat"].to_list()), crs=4326).to_crs(MA_CRS)
    # A latitude-longitude box, which the Mercator projection draws as a rectangle.
    padded = gpd.GeoSeries([box(*study.total_bounds).buffer(FRAME_PAD_M, join_style="mitre")], crs=MA_CRS)
    frame_4326 = box(*padded.to_crs(4326).total_bounds)
    x0, y0, x1, y1 = gpd.GeoSeries([frame_4326], crs=4326).to_crs(3857).total_bounds
    frame = gpd.GeoSeries([frame_4326], crs=4326).to_crs(MA_CRS).iloc[0]
    study_shape = study.union_all()
    campus = points.buffer(CAMPUS_M).union_all().intersection(study_shape)
    near = points.buffer(NEAR_M).union_all().intersection(study_shape).difference(campus)  # a ring, no overlap

    def feature(geom, **props):
        geom = gpd.GeoSeries([geom], crs=MA_CRS).simplify(15).to_crs(4326).iloc[0]
        return {"type": "Feature", "properties": props, "geometry": rounded(geom)}

    town_features = []
    for name, geom in sorted(zip(towns["municipality"], towns.geometry)):
        clipped = geom.intersection(frame)
        if not clipped.is_empty:
            town_features.append(feature(clipped, name=name, study=name in STUDY_AREA))
    return {
        "towns": town_features,
        "zones": [feature(near, zone=ZONE_LABELS["near"]), feature(campus, zone=ZONE_LABELS["campus"])],
        "town_labels": [{"label": n.removesuffix(" Town"), "lat": lat, "lng": lng}
                        for n, (lat, lng) in sorted(TOWN_LABEL_AT.items())],
        "frame": {"type": "Feature", "properties": {}, "geometry": rounded(frame_4326)},
        "aspect": (y1 - y0) / (x1 - x0),
    }


def same_station(st: pl.DataFrame) -> pl.Series:
    """A group number shared by station records within SAME_STATION_M of each other (chains included)."""
    import geopandas as gpd

    points = gpd.GeoSeries(gpd.points_from_xy(st["lng"].to_list(), st["lat"].to_list()), crs=4326).to_crs(MA_CRS)
    merged = points.buffer(SAME_STATION_M / 2).union_all()
    groups = gpd.GeoSeries(list(getattr(merged, "geoms", [merged])), crs=MA_CRS)
    _, group = groups.sindex.query(points, predicate="intersects")
    return pl.Series("group", group)


def station_data(source: str) -> pl.DataFrame:
    """Study-area stations with their zone, nearest major campus and average daily use between their first
    and last recorded day. Records of one station under several IDs are combined, and named and placed by
    the busiest."""
    if source == "Bluebikes":
        st = read("bluebikes_station_campus.csv", schema_overrides={"station_id": pl.Utf8}).join(
            read("bluebikes_stations.csv", schema_overrides={"station_id": pl.Utf8}).select(
                "station_id", "first_date", "last_date"), on="station_id")
        total = "total_trips"
    else:
        st = read("mbta_stations.csv").rename({"stop_id": "station_id"})
        total = "total_entries"
    st = st.filter(pl.col("in_study_area") & pl.col("lat").is_not_null())
    return (
        st.with_columns(same_station(st))
        .sort(total, "station_id", descending=[True, False])
        .group_by("group", maintain_order=True)
        .agg(pl.all().exclude(total, "first_date", "last_date").first(), pl.col(total).sum(),
             pl.col("first_date").min(), pl.col("last_date").max())
        .with_columns(
            (pl.col(total) / ((pl.col("last_date") - pl.col("first_date")).dt.total_days() + 1)).round(1)
            .alias("per_day"),
            pl.col("campus_zone").replace_strict(ZONE_LABELS, default="Unknown").alias("zone"),
            pl.col("campus_institution").replace(SHORT_NAMES).alias("nearest_campus"),
        )
        .select("station_id", "station_name", "lat", "lng", "municipality", "zone", "nearest_campus",
                "campus_distance_m", "per_day")
        .sort("per_day", "station_id", descending=[True, False])  # small stations drawn last, on top
    )


def halo_text(data, t: dict, projection: dict, color: str, **mark) -> list:
    """A label drawn twice: a thick surface-colored outline under it keeps it legible over the map."""
    enc = {"longitude": "lng:Q", "latitude": "lat:Q", "text": "label:N"}
    under = alt.Chart(data).mark_text(stroke=t["surface"], strokeWidth=3, strokeJoin="round", color=t["surface"],
                                      **mark).encode(**enc).project(**projection)
    over = alt.Chart(data).mark_text(color=color, **mark).encode(**enc).project(**projection)
    return [under, over]


def map_panel(t: dict, source: str, unit: str, shape: str, size_range: list[int]) -> alt.LayerChart:
    layers = map_layers()
    projection = {"type": "mercator", "fit": layers["frame"]}
    zones = [ZONE_LABELS["campus"], ZONE_LABELS["near"]]
    towns = alt.Chart(alt.Data(values=layers["towns"])).mark_geoshape(strokeWidth=1).encode(
        fill=alt.condition("datum.properties.study", alt.value(t["surface"]), alt.value(t["page"])),
        stroke=alt.condition("datum.properties.study", alt.value(t["muted"]), alt.value(t["grid"])),
    ).project(**projection)
    zone_areas = alt.Chart(alt.Data(values=layers["zones"])).mark_geoshape(stroke=None).encode(
        fill=alt.Fill("properties.zone:N", title=None, sort=zones,
                      scale=alt.Scale(domain=zones, range=[t["ordinal"][1], t["ordinal"][0]]),
                      legend=alt.Legend(symbolOpacity=ZONE_OPACITY)),
        fillOpacity=alt.value(ZONE_OPACITY),
    ).project(**projection)
    town_rows = pl.DataFrame(layers["town_labels"])
    df = station_data(source)
    stations = alt.Chart(df).mark_point(shape=shape, filled=True, opacity=0.85, stroke=t["surface"],
                                        strokeWidth=1).encode(
        longitude="lng:Q", latitude="lat:Q",
        size=alt.Size("per_day:Q", title=f"Average {unit} per day", scale=alt.Scale(type="sqrt", range=size_range),
                      legend=alt.Legend(orient="bottom", direction="horizontal", symbolFillColor=t["ink2"],
                                        symbolStrokeColor=t["surface"], tickCount=4)),
        color=alt.value(t["ink2"]),
        tooltip=[alt.Tooltip("station_name:N", title="Station"), alt.Tooltip("municipality:N", title="Town"),
                 alt.Tooltip("zone:N", title="Zone"), alt.Tooltip("nearest_campus:N", title="Nearest large campus"),
                 alt.Tooltip("campus_distance_m:Q", title="Distance (m)", format=",.0f"),
                 alt.Tooltip("per_day:Q", title=f"Average {unit} per day", format=",.1~f")],
    ).project(**projection)
    raw_campuses = read("campus_points.csv", schema_overrides={"unitid": pl.Utf8}).filter(pl.col("major"))
    # Each institution's own IPEDS point carries its name (a merged college's campus keeps its own name).
    named = raw_campuses.filter((pl.col("source") == "ipeds") & (pl.col("campus_name") == pl.col("institution")))
    campuses = raw_campuses.with_columns(pl.col("institution").replace(SHORT_NAMES))
    marks = alt.Chart(campuses).mark_point(shape="cross", size=60, filled=True, color=t["series2"], opacity=1).encode(
        longitude="lng:Q", latitude="lat:Q",
        tooltip=[alt.Tooltip("institution:N", title="Campus of"), alt.Tooltip("campus_name:N", title="Site"),
                 alt.Tooltip("typical_in_person:Q", title="Median fall in-person enrollment", format=",.0f")],
    ).project(**projection)
    town_labels = halo_text(town_rows, t, projection, t["muted"], fontSize=11, fontWeight=600)
    label_layers = []
    for unitid, (text, align, dx, dy) in sorted(CAMPUS_LABELS.items()):
        row = named.filter(pl.col("unitid") == unitid).select("lng", "lat").with_columns(
            pl.lit(text).alias("label"))
        label_layers += halo_text(row, t, projection, t["ink"], align=align, dx=dx, dy=dy, fontSize=11,
                                  fontWeight=600)
    return alt.layer(towns, zone_areas, *town_labels, stations, marks, *label_layers).properties(
        width=MAP_WIDTH, height=round(MAP_WIDTH * layers["aspect"]))


MAP_STYLE = {"Bluebikes": ("trips started", "circle", [3, 90]), "MBTA": ("gate entries", "square", [8, 150])}


def map_chart_for(source: str):
    unit, shape, size_range = MAP_STYLE[source]
    return lambda t: map_panel(t, source, unit, shape, size_range)


def map_table_for(source: str):
    unit = MAP_STYLE[source][0]

    def table() -> pl.DataFrame:
        return station_data(source).select(
            pl.col("station_name").alias("Station"), pl.col("municipality").alias("Town"),
            pl.col("zone").alias("Zone"), pl.col("nearest_campus").alias("Nearest large campus"),
            pl.col("campus_distance_m").cast(pl.Int64).alias("Distance (m)"),
            pl.col("per_day").alias(f"Average {unit} per day"),
        ).sort("Zone", "Station")
    return table


def zone_note_for(source: str):
    def note() -> str:
        c = station_data(source).group_by("zone").len()
        n = dict(zip(c["zone"], c["len"]))
        return (f"{n.get(ZONE_LABELS['campus'], 0)} campus, {n.get(ZONE_LABELS['near'], 0)} near and "
                f"{n.get(ZONE_LABELS['away'], 0)} away stations.")
    return note


# ------------------------------------------------------------------ E year explorer

EXPLORER_AXIS = 180  # width of the y-axis labels, the same in every panel so the weeks line up
EXPLORER_PLOT = WIDTH - EXPLORER_AXIS
EXPLORER_UNIVERSITIES = 10
EXPLORER_PERIOD = {"onset": "COVID-19 onset", "lockdown": "COVID-19 lockdown",
                   "remote_year": "COVID-19: remote or hybrid"}
SELECTED_WEEK = "datum.fy == year && datum.week_index == week"


def week_of_year() -> pl.Expr:
    """Week of the academic year, from 1: week 1 is the week whose Thursday falls on 1-7 August."""
    thursday = pl.col("week_start") + pl.duration(days=3)
    return ((thursday - pl.date(fall_year(pl.col("week_start")), 8, 1)).dt.total_days() // 7 + 1).alias("week_index")


def text(col: str, fn) -> pl.Expr:
    return pl.col(col).map_elements(fn, return_dtype=pl.Utf8)


def span(low: pl.Expr, high: pl.Expr) -> pl.Expr:
    """'low–high', or one value when both ends are the same."""
    return pl.when(low == high).then(low).otherwise(low + "–" + high)


def explorer_data() -> pl.DataFrame:
    """The weekly range of students away and of the population, for every full academic year (August to July),
    with the text the tiles show."""
    latest_estimate = read("population_annual.csv")["year"].max()
    millions = lambda v: f"{v / 1e6:.3f}M"  # noqa: E731
    df = away_data().with_columns(academic_year_columns()).with_columns(week_of_year())
    full = df.group_by("fy").agg(pl.len().alias("weeks")).filter(pl.col("weeks") >= 52)
    return df.join(full, on="fy").with_columns(
        (pl.col("ref_start") + pl.duration(days=3)).alias("ref_thursday"),
        pl.col("week_start").dt.strftime("%b %-d, %Y").alias("week_label"),
        pl.col("covid_period").replace_strict(EXPLORER_PERIOD, default=None)
        .fill_null(pl.col("academic_year").str.replace("-", "–") + " academic year").alias("period_label"),
        ((pl.col("presence_index") * 100).round(0).cast(pl.Int64).cast(pl.Utf8) + "%").alias("index_label"),
        text("est_students_away", "{:,}".format).fill_null(pl.lit(NO_ESTIMATE)).alias("away_label"),
        ("95% interval " + span(text("est_students_away_low", "{:,}".format),
                                text("est_students_away_high", "{:,}".format)))
        .fill_null("possible " + span(text("min_students_away", "{:,}".format), text("max_students_away", "{:,}".format)))
        .alias("away_note"),
        text("est_population", millions).fill_null(pl.lit(NO_ESTIMATE)).alias("population_label"),
        ("95% interval " + span(text("est_population_low", millions), text("est_population_high", millions)))
        .fill_null(pl.when(pl.col("population_extrapolated"))
                   .then("Census " + text("census_population", millions) + f", held at July {latest_estimate}")
                   .otherwise("Census resident population " + text("census_population", millions)))
        .alias("population_note"),
    ).sort("week_start")


def explorer_calendars() -> pl.DataFrame:
    """Weekly calendar state of the largest universities with collected calendars, for the explorer's years."""
    names = calendar_order()[:EXPLORER_UNIVERSITIES]
    years = explorer_data()["fy"].unique().to_list()
    return (
        calendar_data().filter(pl.col("institution").is_in(names) & pl.col("fy").is_in(years))
        .with_columns(week_of_year(), pl.col("institution").replace(SHORT_NAMES).alias("university"),
                      pl.col("week_start").dt.strftime("%b %-d, %Y").alias("week_label"))
        .select("university", "fy", "week_index", "week_label", "ref_start", "ref_end", "state", "days_in_session")
    )


TILES = [  # label, value column, note column, width in pixels
    ("Week of", "week_label", "period_label", 170),
    ("Students in session", "index_label", None, 160),
    ("College students away, estimate", "away_label", "away_note", 200),
    ("Population this week, estimate", "population_label", "population_note", 230),
]


def explorer_tiles(df: pl.DataFrame, t: dict) -> alt.LayerChart:
    """The selected week in numbers: one tile per measure, each a label, a value and a note. The panels'
    plot areas line up, so the tiles start under the axis labels of the panels below."""
    week = alt.Chart(df).transform_filter(SELECTED_WEEK)
    layers, x = [], -EXPLORER_AXIS
    for label, value, note, width in TILES:
        style = {"align": "left", "baseline": "top", "limit": width - 8}
        layers += [
            week.mark_text(fontSize=11, color=t["muted"], **style).encode(x=alt.value(x), y=alt.value(0),
                                                                          text=alt.value(label)),
            week.mark_text(fontSize=18, fontWeight=600, color=t["ink"], **style).encode(
                x=alt.value(x), y=alt.value(17), text=f"{value}:N"),
            week.mark_text(fontSize=11, color=t["ink2"], **style).encode(
                x=alt.value(x), y=alt.value(43), text=f"{note}:N" if note else alt.value("Student Presence Index")),
        ]
        x += width
    return alt.layer(*layers).properties(width=EXPLORER_PLOT, height=56)


def explorer_population(df: pl.DataFrame, t: dict) -> alt.LayerChart:
    height = 220
    x = alt.X("ref_thursday:T", title=None, scale=alt.Scale(domain=REFERENCE_YEAR), axis=month_axis())
    step = 50_000
    domain = [math.floor(df["min_effective_population"].min() / step) * step,
              math.ceil(df["census_population"].max() / step) * step]
    scale = alt.Scale(domain=domain)
    axis = alt.Axis(labelExpr=COMPACT, tickCount=5, domain=False, ticks=False,
                    minExtent=EXPLORER_AXIS, maxExtent=EXPLORER_AXIS)
    y = alt.Y("population:Q", title=None, scale=scale, axis=axis)
    year = alt.Chart(df).transform_filter("datum.fy == year")
    band = year.mark_area(color=t["series2"], opacity=0.10).encode(
        x=x, y=alt.Y("min_effective_population:Q", title=None, scale=scale, axis=axis),
        y2="max_effective_population:Q")
    estimate = estimate_band(year, t, x, scale, axis)
    central = estimate_line(year, t, x, scale, axis)
    series = {"census_population": CENSUS, "max_effective_population": CEILING, "min_effective_population": FLOOR}
    identity = alt.Scale(domain=list(series.values()), range=[t["series1"], t["series3"], t["series2"]])
    folded = year.transform_fold(list(series), as_=["key", "population"]).transform_calculate(
        series=f"{json.dumps(series)}[datum.key]")
    lines = folded.mark_line(strokeWidth=2, strokeJoin="round", strokeCap="round").encode(
        x=x, y=y, color=alt.Color("series:N", title=None, scale=identity, legend=alt.Legend(columns=1)),
        detail="series:N")
    hover = alt.selection_point(name="hover_explorer", on="pointerover", fields=["week_index"], empty=False,
                                clear="pointerout")
    columns = year.mark_bar(opacity=0, cursor="pointer").encode(
        x="ref_start:T", x2="ref_end:T", y=alt.value(0), y2=alt.value(height),
        tooltip=[alt.Tooltip("week_label:N", title="Week of"),
                 alt.Tooltip("presence_index:Q", title=INDEX, format=".2f"),
                 alt.Tooltip("census_population:Q", title=CENSUS, format=",.0f"),
                 alt.Tooltip("max_effective_population:Q", title="Highest possible population", format=",.0f"),
                 alt.Tooltip("min_effective_population:Q", title="Lowest possible population", format=",.0f"),
                 alt.Tooltip("min_students_away:Q", title="Fewest resident students away", format=",.0f"),
                 alt.Tooltip("max_students_away:Q", title="Most resident students away", format=",.0f"),
                 *ESTIMATE_TOOLTIP],
    ).add_params(hover)
    hover_rule = year.mark_rule(color=t["muted"], strokeWidth=1).encode(
        x="ref_thursday:T", opacity=alt.condition(hover, alt.value(1), alt.value(0)))
    week = alt.Chart(df).transform_filter(SELECTED_WEEK)
    rule = week.mark_rule(color=t["ink2"], strokeWidth=1.5).encode(x="ref_thursday:T")
    dots = folded.transform_filter(SELECTED_WEEK).mark_circle(
        size=70, stroke=t["surface"], strokeWidth=2, opacity=1).encode(
        x=x, y=y, color=alt.Color("series:N", scale=identity, legend=None))
    return alt.layer(band, estimate, columns, hover_rule, rule, lines, central, dots).properties(
        width=EXPLORER_PLOT, height=height,
        title=alt.Title("Resident population when students leave: possible range and estimate", fontSize=12,
                        fontWeight=600, color=t["ink"]))


def explorer_strip(t: dict) -> alt.LayerChart:
    df = iso(explorer_calendars(), "ref_start", "ref_end")
    order = [SHORT_NAMES.get(n, n) for n in calendar_order()[:EXPLORER_UNIVERSITIES]]
    year = alt.Chart(df).transform_filter("datum.fy == year")
    cells = year.mark_rect(stroke=t["surface"], strokeWidth=1, cursor="pointer").encode(
        x=alt.X("ref_start:T", title=None, scale=alt.Scale(domain=REFERENCE_YEAR), axis=month_axis()),
        x2="ref_end:T",
        y=alt.Y("university:N", sort=order, title=None,
                axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelFontSize=10,
                              labelLimit=EXPLORER_AXIS - 8, minExtent=EXPLORER_AXIS, maxExtent=EXPLORER_AXIS)),
        color=alt.Color("state:N", title=None,
                        scale=alt.Scale(domain=[IN_SESSION, PARTIAL, BREAK, SUMMER],
                                        range=[t["ordinal"][2], t["ordinal"][1], t["ordinal"][0], t["neutral"]])),
        tooltip=[alt.Tooltip("university:N", title="University"), alt.Tooltip("week_label:N", title="Week of"),
                 alt.Tooltip("state:N", title="Status"), alt.Tooltip("days_in_session:Q", title="Days in session")],
    )
    outline = alt.Chart(df).transform_filter(SELECTED_WEEK).transform_aggregate(
        ref_start="min(ref_start)", ref_end="max(ref_end)").mark_rect(
        fill=None, stroke=t["ink"], strokeWidth=1.5).encode(
        x="ref_start:T", x2="ref_end:T", y=alt.value(0), y2=alt.value(EXPLORER_UNIVERSITIES * 14))
    return alt.layer(cells, outline).properties(
        width=EXPLORER_PLOT, height=EXPLORER_UNIVERSITIES * 14,
        title=alt.Title(f"Academic calendars of the {EXPLORER_UNIVERSITIES} largest universities with collected "
                        "calendars", fontSize=12, fontWeight=600, color=t["ink"]))


def explorer_chart(t: dict) -> alt.TopLevelMixin:
    df = iso(explorer_data(), "week_start", "ref_start", "ref_end", "ref_thursday")
    df = df.select("fy", "week_index", "ref_start", "ref_end", "ref_thursday", "presence_index",
                   "census_population", "min_effective_population", "max_effective_population",
                   "min_students_away", "max_students_away", "est_population", "est_population_low",
                   "est_population_high", "est_run", "est_population_text", "est_away_text",
                   "week_label", "period_label", "index_label", "away_label", "away_note",
                   "population_label", "population_note")
    year = alt.param(name="year", value=df["fy"].max())
    week = alt.param(name="week", value=1)
    return alt.vconcat(explorer_tiles(df, t), explorer_population(df, t), explorer_strip(t), spacing=22) \
        .resolve_scale(color="independent", fill="independent", strokeDash="independent").add_params(year, week)


def explorer_controls() -> str:
    """The year select (each option carries its weeks' dates), the week slider and the play button."""
    years = (explorer_data().sort("week_index").group_by("fy", "academic_year", maintain_order=False)
             .agg(pl.col("week_label")).sort("fy"))
    latest = years["fy"].max()
    options = "".join(
        f"<option value='{fy}' data-weeks='{html.escape(json.dumps(labels))}'"
        f"{' selected' if fy == latest else ''}>{html.escape(name.replace('-', '–'))}</option>"
        for fy, name, labels in years.iter_rows())
    weeks = len(years.filter(pl.col("fy") == latest)["week_label"][0])
    return (f"<label>Academic year <select data-signal='year'>{options}</select></label>"
            f"<label class='week'>Week <input type='range' min='1' max='{weeks}' step='1' value='1' "
            "data-signal='week'></label><output></output><button type='button'>Play</button>")


def explorer_table() -> pl.DataFrame:
    return explorer_data().select(
        pl.col("week_start").alias("Week of"), pl.col("academic_year").alias("Academic year"),
        pl.col("presence_index").round(2).alias(INDEX),
        pl.col("min_students_away").alias("Fewest resident students away"),
        pl.col("est_students_away").alias("Students away, estimate"),
        pl.col("est_students_away_low").alias("Students away, 95% low"),
        pl.col("est_students_away_high").alias("Students away, 95% high"),
        pl.col("max_students_away").alias("Most resident students away"),
        pl.col("est_population").alias("Estimated population"),
        pl.col("est_population_low").alias("Estimated population, 95% low"),
        pl.col("est_population_high").alias("Estimated population, 95% high"),
        pl.col("min_effective_population").alias("Lowest possible population"),
        pl.col("max_effective_population").alias("Highest possible population"),
        pl.col("census_population").alias("Census population"),
    )


def explorer_note() -> str:
    df = explorer_data()
    first, last = df["academic_year"].min(), df["academic_year"].max()
    held = df.filter(pl.col("population_extrapolated"))["week_start"].min()
    latest_estimate = read("population_annual.csv")["year"].max()
    return (f"Full academic years only, {first.replace('-', '–')} to {last.replace('-', '–')}. From the week of "
            f"{held:%B} {held.day}, {held.year}, the Census population is held at its July {latest_estimate} "
            "estimate. The population axis is the same for every year and does not start at zero.")


def explorer_calendar_note() -> str:
    e = read("enrollment_annual.csv", schema_overrides={"unitid": pl.Utf8})
    year = e["fall_year"].max()
    latest = e.filter(pl.col("fall_year") == year)
    calendar = read("academic_calendar.csv", schema_overrides={"unitid": pl.Utf8})
    names = calendar_order()[:EXPLORER_UNIVERSITIES]
    shown = calendar.filter(pl.col("institution").is_in(names))["unitid"].unique().to_list()
    share = latest.filter(pl.col("unitid").is_in(shown))["in_person"].sum() / latest["in_person"].sum()
    return (f"The calendar rows are the {EXPLORER_UNIVERSITIES} largest universities with collected calendars "
            f"({share:.0%} of fall {year} in-person students), largest first; the Student Presence Index uses "
            "every institution. Calendars record scheduled dates, so spring 2020 still shows as in session, while "
            "the population range counts students as away during the lockdown.")


# ------------------------------------------------------------------ sections

def calendar_note() -> str:
    calendar = read("academic_calendar.csv")
    collected = calendar.filter(pl.col("status").is_in(["verified", "estimated"]))
    n_est = (collected["status"] == "estimated").sum()
    return (f"Academic calendars: {n_est} of {len(collected)} dates are estimated from each university's other "
            "years; the calendar chart marks which years.")


CALENDAR_NOTE = calendar_note


SECTION_A = {
    "slug": "a_data_overview",
    "title": "What data we have",
    "intro": "Section A of the Boston Breathes figures: which datasets cover which years, and what the main "
             "inputs look like before any analysis. All values come from data/processed/.",
    "charts": [
        {
            "name": "a1_coverage",
            "title": "Coverage of every dataset, 2015–2026",
            "question": "Which years does each dataset cover, and where are values filled in rather than observed?",
            "notes": ["Filled in: IPEDS enrollment after fall 2023 and before fall 2015 uses the nearest published "
                      "fall; ACS and Census values beyond their latest release are held at it.",
                      CALENDAR_NOTE,
                      "Street counts are single days (about 90 locations, a few days a year), shown as ticks."],
            "chart": coverage_chart, "table": coverage_table,
        },
        {
            "name": "a2_bluebikes",
            "title": "Bluebikes trips and network size, by week",
            "question": "How did activity grow, how seasonal is it, and what did COVID-19 do?",
            "notes": ["Complete Monday-to-Sunday weeks only. Network size is the average number of stations with at "
                      "least one trip per day, which accounts for winter closures and growth.",
                      "The two measures are on separate charts because their scales differ."],
            "chart": bluebikes_chart, "table": bluebikes_table,
        },
        {
            "name": "a3_calendars",
            "title": "Academic calendars of the universities with collected calendars",
            "question": "When is each university in session, and which years rely on estimated dates?",
            "notes": [calendar_coverage_note,
                      "Each row is an academic year from August to July. * marks a year with at least one "
                      "estimated date (hover a cell to see which).",
                      "Calendars record scheduled dates, so spring 2020 still shows as in session; the move to "
                      "remote learning is handled separately in the Student Presence Index."],
            "chart": calendar_chart, "table": calendar_table,
        },
        {
            "name": "a4_enrollment",
            "title": "Fall enrollment of the largest institutions",
            "question": "Who are the largest institutions, and how many of their students study only online?",
            "notes": ["Fall 2020: universities teaching fully online reported most students as online only (e.g. "
                      "Harvard, UMass Boston); those teaching in hybrid mode reported almost none (e.g. Boston "
                      "University, Northeastern), although some of their students studied from home.",
                      "Northeastern's jump in fall 2021 includes students of its other U.S. campuses, which IPEDS "
                      "does not report separately. Each chart has its own scale."],
            "chart": enrollment_chart, "table": enrollment_table,
        },
    ],
}

SECTION_B = {
    "slug": "b_student_presence",
    "title": "The Student Presence Index",
    "intro": "Section B of the Boston Breathes figures: the weekly share of students in session, how regular "
             "the academic year is, and how much the population could change when students leave. All values "
             "come from data/processed/student_presence_weekly.csv.",
    "charts": [
        {
            "name": "b5_presence_index",
            "title": "Student Presence Index, by week",
            "question": "What share of the area's students is in session each week, 2015–2026?",
            "notes": ["The index is in-person enrollment times the share of each week its university is in "
                      "session, divided by normal enrollment: 100% when every university is in session, 0% when "
                      "all are on break. Universities without a collected calendar follow the average of those with one.",
                      "Orange shading is the share of students on summer break, kept apart from other breaks. "
                      "During the lockdown students count as away; in 2020–21 the index uses in-person enrollment, "
                      "so it stays near 58%.",
                      "Weeks still to come follow the universities' published calendars."],
            "chart": presence_chart, "table": presence_table,
        },
        {
            "name": "b6_typical_year",
            "title": "The academic year, one line per year",
            "question": "How regular is the academic rhythm from year to year?",
            "notes": ["Each line is an academic year from August to July; the most recent complete year is "
                      "highlighted.",
                      "Left out: 2014–15 (starts in late December), 2019–20 and 2020–21 (COVID-19), and 2026–27 "
                      "(not over yet); the table lists every year."],
            "chart": typical_year_chart, "table": typical_year_table,
        },
        {
            "name": "b32_presence_index_function",
            "title": "How the Student Presence Index is computed",
            "question": "How is the index built from the universities' calendars?",
            "notes": ["Each institution counts its in-person students times the share of the week it is in "
                      "session; the index adds these up over every institution in the study area and divides by "
                      "all in-person students. Example: a week in March 2025, when some of the largest universities "
                      "had spring break and others did not. Institutions without a collected calendar follow the "
                      "average of those with one."],
            "chart": index_function_chart, "table": index_function_table,
        },
        {
            "name": "b7_population_bounds",
            "title": "Resident population when students leave: possible range and estimate",
            "question": "How large is the seasonal swing?",
            "notes": ["The blue line is the Census resident population, which already includes students living "
                      "here during the school year. The light band is the possible range: the upper line takes away "
                      "only students in university housing whose residence halls are closed; the lower line takes "
                      "away every resident college student not living with their parents whose school is out of "
                      "session.",
                      estimate_note,
                      away_note,
                      dorm_bound_note,
                      housing_note,
                      "The axis does not start at zero."],
            "chart": population_chart, "table": population_table,
        },
    ],
}

SECTION_C = {
    "slug": "c_activity_vs_presence",
    "title": "Do travel records follow the students?",
    "intro": "Section C of the Boston Breathes figures: whether activity near campuses rises and falls with the "
             "Student Presence Index. These are the checks in data/processed/presence_evaluation.csv; no model "
             "is fitted.",
    "charts": [
        {
            "name": "c8_bluebikes_ratio",
            "title": "Bluebikes: campus trips per away trip, and the index",
            "question": "Does the share of trips near campuses move with the share of students in session?",
            "notes": ["Top: Bluebikes trips starting at campus-zone stations (within 400 m of a large campus) for "
                      "each trip starting more than 1 km from any campus. Weather and citywide events affect both, "
                      "so the ratio mostly removes them. Bottom: the Student Presence Index for the same weeks.",
                      "Correlations use the logarithm of the ratio, within each year."],
            "chart": ratio_chart_for("Bluebikes"), "table": ratio_table_for("Bluebikes"),
        },
        {
            "name": "c9_mbta_ratio",
            "title": "MBTA: campus entries per away entry, and the index",
            "question": "Does the same hold for subway entries?",
            "notes": ["Gated MBTA entries at campus-zone stations per entry at away-zone stations. Campus-zone "
                      "stations also serve commuters and events, and the street-level Green Line stops at Boston "
                      "University and Northeastern have no fare gates, so the student signal is weaker."],
            "chart": ratio_chart_for("MBTA"), "table": ratio_table_for("MBTA"),
        },
        {
            "name": "c10_correlation_by_year",
            "title": "How closely campus activity follows the index, year by year",
            "question": "Is the link stable over time, and for both sources?",
            "notes": [correlation_note,
                      "Bluebikes was weak while the network was small and is strong since stations filled in "
                      "around campuses."],
            "chart": correlation_chart, "table": correlation_table,
        },
        {
            "name": "c11_break_dips",
            "title": "Campus activity in break weeks",
            "question": "Do campuses empty out when their university is on break?",
            "notes": [dip_note,
                      "Faint dots are single breaks; diamonds are medians. Normal years only. Boston College has no "
                      "Bluebikes station within 400 m of its campus, and Tufts' are at its health-sciences campus, "
                      "which follows other calendars, so both are left out."],
            "chart": dip_chart, "table": dip_table,
        },
        {
            "name": "c12_street_counts",
            "title": "Street counts: September against June at the same location",
            "question": "Do bicycles near campuses rise when students return, while cars do not?",
            "notes": ["Boston's 24-hour counts on weekdays, at locations counted in both June and September of the "
                      "same year. Faint dots are location-years; diamonds are medians. The axis is a ratio scale, "
                      "so doubling and halving are the same distance from no change."],
            "chart": street_chart, "table": street_table,
        },
    ],
}

SECTION_D = {
    "slug": "d_map",
    "title": "Where campuses and stations are",
    "intro": "Section D of the Boston Breathes figures: the campus zones used throughout the analysis, and the "
             "Bluebikes and MBTA stations in the study area, the 22 cities and towns of the Metropolitan Area "
             "Planning Council's Inner Core.",
    "charts": [
        {
            "name": "d13_bluebikes_map",
            "title": "Bluebikes stations and campus zones",
            "question": "Which Bluebikes stations count as campus, near or away?",
            "notes": [f"Shaded areas are within {CAMPUS_M} m (campus) and {NEAR_M / 1000:g} km (near) of a campus "
                      f"of a large institution (median fall in-person enrollment of {MAJOR_MIN_STUDENTS:,} or more), "
                      "clipped to the study area, whose towns are outlined; orange crosses are those campus points. "
                      "Stations elsewhere in the study area are away.",
                      zone_note_for("Bluebikes"),
                      f"Bluebikes renumbered its stations in 2023; records within {SAME_STATION_M} m of each other "
                      "(one station under its old and new IDs) are drawn and counted as one station. Stations are "
                      "sized by average trips started per day between their first and last recorded day. Outside "
                      "Boston, Cambridge, Somerville and Brookline, Bluebikes opened in 2019–2022, apart from one "
                      "employer station in Quincy."],
            "chart": map_chart_for("Bluebikes"), "table": map_table_for("Bluebikes"),
        },
        {
            "name": "d14_mbta_map",
            "title": "MBTA gated stations and campus zones",
            "question": "Which MBTA stations count as campus, near or away?",
            "notes": ["The same campus zones as the Bluebikes map.",
                      zone_note_for("MBTA"),
                      "Stations are sized by average gate entries per day between their first and last recorded "
                      "day. Street-level stops without fare gates, such as most of the Green Line, are not included; "
                      "the Mattapan trolley is reported as one line and drawn at Mattapan station."],
            "chart": map_chart_for("MBTA"), "table": map_table_for("MBTA"),
        },
    ],
}

VERSION_LABELS = {
    "dorm closures only": "Only students in closed residence halls",
    "every student out of session not living with parents": "Every student not living with parents (chosen)",
    "one share away": "Same fraction leaves every break (estimated)",
    "summer and breaks": "One fraction for summer, one for breaks (estimated)",
    "each kind of break": "A fraction for each kind of break (estimated)",
}
TEST_LABEL = "Test: January–September 2026 from 2022–2025, scored once"
VALIDATION_LABEL = "Validation: 2023, 2024, 2025 from the years before; 2022–25 from 2016–19"
SIGNED_PCT = "(datum.value > 0 ? '+' : '') + datum.value + '%'"


def version_test_data() -> pl.DataFrame:
    forward = read("population_model_forward.csv").filter(
        (pl.col("measure") == pm.MAIN_MEASURE) & (pl.col("metric") == "rmse_change_pct")
        & pl.col("version").is_in(list(VERSION_LABELS)))
    return forward.select(
        pl.col("version").replace_strict(VERSION_LABELS).alias("version_label"),
        pl.when(pl.col("evaluation") == "test").then(pl.lit(TEST_LABEL)).otherwise(pl.lit(VALIDATION_LABEL))
        .alias("kind"),
        pl.format("{} from {}", "test_years", "train_years").str.replace_all("-", "–").alias("split"),
        pl.col("value").round(1).alias("change_pct"))


def version_test_chart(t: dict) -> alt.TopLevelMixin:
    df = version_test_data()
    order = list(VERSION_LABELS.values())
    kinds = alt.Scale(domain=[TEST_LABEL, VALIDATION_LABEL], range=[t["series1"], t["series2"]])
    low = math.floor(df["change_pct"].min() / 5) * 5
    x = alt.X("change_pct:Q", title="Change in error on later years' weekend travel, against nobody leaving (%)",
              scale=alt.Scale(domain=[low, 0]), axis=alt.Axis(tickCount=6, labelExpr=SIGNED_PCT))
    y = alt.Y("version_label:N", sort=order, title=None,
              axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=340))
    color = alt.Color("kind:N", title=None, scale=kinds, legend=alt.Legend(symbolOpacity=1, direction="vertical"))
    tooltip = [alt.Tooltip("version_label:N", title="Who leaves"), alt.Tooltip("split:N", title="Predicted"),
               alt.Tooltip("change_pct:Q", title="Change in error (%)", format="+.1f")]
    test = df.filter(pl.col("kind") == TEST_LABEL)
    bars = alt.Chart(test).mark_bar(height=14, cornerRadiusEnd=4).encode(x=x, y=y, color=color, tooltip=tooltip)
    width = WIDTH - 340
    # The test value inside the bar's end at zero, where no validation dot falls.
    labels = alt.Chart(test).mark_text(align="right", dx=-6, fontSize=11, fontWeight=600, color=t["surface"]).encode(
        x=alt.value(width), y=y, text=alt.Text("change_pct:Q", format="+.1f"))
    dots = alt.Chart(df.filter(pl.col("kind") == VALIDATION_LABEL)).mark_circle(
        size=70, opacity=1, stroke=t["surface"], strokeWidth=2).encode(x=x, y=y, color=color, tooltip=tooltip)
    zero = alt.Chart(pl.DataFrame({"x": [0]})).mark_rule(color=t["muted"], strokeWidth=1).encode(x="x:Q")
    return alt.layer(bars, dots, labels, zero).properties(width=width, height=alt.Step(34))


def version_test_table() -> pl.DataFrame:
    return version_test_data().select(
        pl.col("version_label").alias("Who leaves when out of session"), pl.col("split").alias("Predicted"),
        pl.col("change_pct").alias("Change in error against nobody leaving (%)"))


FAMILIES = ["linear, smooth season", "linear, week of year", "gradient boosting"]
TARGETS = ["Bluebikes campus ratio", "MBTA campus ratio", "Bluebikes total", "MBTA total"]


def index_gain_data() -> pl.DataFrame:
    return (read("model_comparison.csv")
            .filter((pl.col("model") == "index") & (pl.col("subset") == "all weeks")
                    & (pl.col("metric") == "rmse_change_pct"))
            .select("target", "family", pl.col("value").round(1).alias("change_pct"), pl.col("n").alias("weeks")))


def index_gain_chart(t: dict) -> alt.TopLevelMixin:
    df = index_gain_data()
    identity = alt.Scale(domain=FAMILIES, range=[t["series1"], t["series2"], t["series3"]])
    low = math.floor(df["change_pct"].min() / 2) * 2
    high = max(2, math.ceil(df["change_pct"].max() / 2) * 2)
    x = alt.X("change_pct:Q", title="Change in held-out error when the Student Presence Index is added (%)",
              scale=alt.Scale(domain=[low, high]), axis=alt.Axis(tickCount=6, labelExpr=SIGNED_PCT))
    y = alt.Y("target:N", sort=TARGETS, title=None,
              axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelFontWeight=600, labelPadding=8))
    y_offset = alt.YOffset("family:N", sort=FAMILIES, scale=alt.Scale(paddingOuter=0.2))
    color = alt.Color("family:N", title=None, scale=identity, sort=FAMILIES)
    tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("family:N", title="Model family"),
               alt.Tooltip("change_pct:Q", title="Change in error (%)", format="+.1f"),
               alt.Tooltip("weeks:Q", title="Weeks")]
    bars = alt.Chart(df).mark_bar(height=12, cornerRadiusEnd=4).encode(
        x=x, y=y, yOffset=y_offset, color=color, tooltip=tooltip)
    label = lambda part, align, dx: alt.Chart(part).mark_text(  # noqa: E731
        align=align, dx=dx, fontSize=10, color=t["ink2"]).encode(
        x=x, y=y, yOffset=y_offset, text=alt.Text("change_pct:Q", format="+.1f"))
    labels = [label(df.filter(pl.col("change_pct") < 0), "right", -5),
              label(df.filter(pl.col("change_pct") >= 0), "left", 5)]
    zero = alt.Chart(pl.DataFrame({"x": [0]})).mark_rule(color=t["muted"], strokeWidth=1).encode(x="x:Q")
    return alt.layer(bars, *labels, zero).properties(width=WIDTH - 260, height=alt.Step(16))


def index_gain_table() -> pl.DataFrame:
    return index_gain_data().select(pl.col("target").alias("Target"), pl.col("family").alias("Model family"),
                                    pl.col("change_pct").alias("Change in held-out error with the index (%)"),
                                    pl.col("weeks").alias("Weeks"))


def family_accuracy_data() -> pl.DataFrame:
    """Held-out accuracy of each travel model family with the index: typical error (the RMSE of the logarithm as a
    percentage) and R²."""
    rows = read("model_comparison.csv").filter(
        (pl.col("model") == "index") & (pl.col("subset") == "all weeks") & pl.col("metric").is_in(["rmse", "r2"]))
    return (rows.pivot(on="metric", index=["target", "family"], values="value")
            .with_columns((100 * (pl.col("rmse").exp() - 1)).round(1).alias("error_pct"), pl.col("r2").round(2))
            .with_columns(pl.format("{}% · R² {}", "error_pct", pl.col("r2").cast(pl.Utf8).str.pad_end(4, "0"))
                          .alias("label"))
            .select("target", "family", "error_pct", "r2", "label"))


def family_accuracy_chart(t: dict) -> alt.TopLevelMixin:
    df = family_accuracy_data()
    identity = alt.Scale(domain=FAMILIES, range=[t["series1"], t["series2"], t["series3"]])
    high = math.ceil(df["error_pct"].max() / 5) * 5 + 5  # room for the labels
    x = alt.X("error_pct:Q", title="Typical error on held-out months (%; lower is better)",
              scale=alt.Scale(domain=[0, high]), axis=alt.Axis(tickCount=5, labelExpr="datum.value + '%'"))
    y = alt.Y("target:N", sort=TARGETS, title=None,
              axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelFontWeight=600, labelPadding=8))
    y_offset = alt.YOffset("family:N", sort=FAMILIES, scale=alt.Scale(paddingOuter=0.2))
    color = alt.Color("family:N", title=None, scale=identity, sort=FAMILIES)
    tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("family:N", title="Model family"),
               alt.Tooltip("error_pct:Q", title="Typical error (%)", format=".1f"),
               alt.Tooltip("r2:Q", title="R²", format=".2f")]
    bars = alt.Chart(df).mark_bar(height=12, cornerRadiusEnd=4).encode(
        x=x, y=y, yOffset=y_offset, color=color, tooltip=tooltip)
    labels = alt.Chart(df).mark_text(align="left", dx=5, fontSize=10, color=t["ink2"]).encode(
        x=x, y=y, yOffset=y_offset, text="label:N")
    return alt.layer(bars, labels).properties(width=WIDTH - 260, height=alt.Step(16))


def family_accuracy_table() -> pl.DataFrame:
    return family_accuracy_data().select(
        pl.col("target").alias("Target"), pl.col("family").alias("Model family"),
        pl.col("error_pct").alias("Typical error on held-out months (%)"), pl.col("r2").alias("R²"))


COMBINED = {"average": "Average of the two", "stacked": "Stacked: weights learned on training weeks",
            "stacked, with the forest": "Stacked, with a random forest",
            "hybrid": "Linear, then trees on what it misses",
            "chosen by cross-validation": "The one chosen by cross-validation"}
SINGLE_NAMES = {"linear, week of year": "linear, week of year", "gradient boosting": "gradient-boosted trees"}


def ensemble_targets_data() -> pl.DataFrame:
    """Held-out error of each combined travel model against the better of the linear model and the trees."""
    return (read("ensemble_targets_accuracy.csv").filter(pl.col("subset") == "all weeks")
            .with_columns(pl.col("model").replace(COMBINED).alias("label"),
                          pl.col("rmse_change_pct").round(1).alias("change_pct"),
                          pl.col("rmse_change_pct_low").round(1).alias("low_pct"),
                          pl.col("rmse_change_pct_high").round(1).alias("high_pct"),
                          pl.col("typical_error_pct").round(1).alias("error_pct"))
            .with_columns(pl.when(pl.col("model") == pl.col("best_single")).then(pl.lit("the best single model"))
                          .when((pl.col("low_pct") == 0) & (pl.col("high_pct") == 0)).then(pl.lit("same as the best single"))
                          .otherwise(pl.format("{}%", pl.col("change_pct").map_elements(
                              lambda v: f"{v:+.1f}".replace("-", "−"), return_dtype=pl.Utf8))).alias("text"))
            .select("target", "model", "kind", "label", "best_single", "error_pct", "change_pct", "low_pct",
                    "high_pct", "text"))


def ensemble_targets_chart(t: dict) -> alt.TopLevelMixin:
    df = ensemble_targets_data()
    combined = df.filter(pl.col("kind") == "combined")
    low = math.floor(combined["low_pct"].min() / 5) * 5
    high = math.ceil(combined["high_pct"].max() / 5) * 5
    order = list(COMBINED.values())
    panels = []
    for i, target in enumerate(TARGETS):
        data = combined.filter(pl.col("target") == target)
        best = df.filter((pl.col("target") == target) & (pl.col("model") == data["best_single"][0])).row(0, named=True)
        x = alt.X("change_pct:Q", title="Change in held-out error against the best single model (%)",
                  scale=alt.Scale(domain=[low, high]),
                  axis=alt.Axis(values=list(range(math.ceil(low / 10) * 10, high + 1, 10)), labelExpr=SIGNED_PCT))
        y = alt.Y("label:N", sort=order, title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=300)
                  if i % 2 == 0 else None)
        tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("label:N", title="Combination"),
                   alt.Tooltip("text:N", title="Change in error"),
                   alt.Tooltip("low_pct:Q", title="95% low (%)", format="+.1f"),
                   alt.Tooltip("high_pct:Q", title="95% high (%)", format="+.1f"),
                   alt.Tooltip("error_pct:Q", title="Typical error (%)", format=".1f")]
        zero = alt.Chart(pl.DataFrame({"x": [0]})).mark_rule(color=t["muted"], strokeDash=[4, 3]).encode(x="x:Q")
        interval = alt.Chart(data).mark_rule(strokeWidth=3, strokeCap="round", color=t["series1"]).encode(
            x="low_pct:Q", x2="high_pct:Q", y=y, tooltip=tooltip)
        dots = alt.Chart(data).mark_circle(size=90, opacity=1, color=t["series1"], stroke=t["surface"],
                                           strokeWidth=2).encode(x=x, y=y, tooltip=tooltip)
        label = lambda **style: alt.Chart(data).mark_text(dy=-12, fontSize=10, **style).encode(  # noqa: E731
            x=x, y=y, text="text:N")
        subtitle = f"best single: {SINGLE_NAMES[best['model']]}, typical error {best['error_pct']:.1f}%"
        panels.append(alt.layer(zero, interval, dots, label(color=t["surface"], stroke=t["surface"], strokeWidth=4),
                                label(color=t["ink2"])).properties(
            width=(WIDTH - 300) // 2, height=alt.Step(34),
            title=alt.Title(target, subtitle=subtitle, fontSize=12, subtitleFontSize=10, anchor="start")))
    return alt.vconcat(alt.hconcat(*panels[:2], spacing=24), alt.hconcat(*panels[2:], spacing=24), spacing=16)


def ensemble_targets_table() -> pl.DataFrame:
    return ensemble_targets_data().select(
        pl.col("target").alias("Target"), pl.col("model").alias("Model"), pl.col("kind").alias("Kind"),
        pl.col("error_pct").alias("Typical error on held-out months (%)"),
        pl.col("change_pct").alias("Change against the best single model (%)"),
        pl.col("low_pct").alias("95% low (%)"), pl.col("high_pct").alias("95% high (%)"))


SIGNAL_NAMES = {"subway_weekday": "Subway, weekdays", "subway_weekend": "Subway, weekends",
                "bikes_weekday": "Bluebikes, weekdays", "bikes_weekend": "Bluebikes, weekends"}
SIGNAL_MODELS = {"best single": "Best single model", "mean of all eleven": "Mean of all eleven families",
                 "stacked, all eleven": "Stacked: weights learned on training years",
                 "chosen by cross-validation, all eleven": "The one chosen by cross-validation"}
EVALUATIONS = ["Validation years (mean)", "2026 test"]


def ensemble_signals_data() -> pl.DataFrame:
    """For each signal, the R² of the best single model and of each combination of all eleven families, each with
    the feature set (and, for the single model, the family) that did best on the validation years."""
    df = read("ensemble_signals_accuracy.csv")
    validation = (df.filter(pl.col("evaluation") == "validation").group_by("signal", "features", "model", "kind")
                  .agg(pl.col("r2").mean().alias("validation")))
    test = df.filter(pl.col("evaluation") == "test").select("signal", "features", "model", pl.col("r2").alias("test"))
    both = validation.join(test, on=["signal", "features", "model"]).with_columns(
        pl.when(pl.col("kind") == "single").then(pl.lit("best single")).otherwise(pl.col("model")).alias("entry"))
    best = (both.filter(pl.col("entry").is_in(list(SIGNAL_MODELS))).sort("validation", descending=True)
            .group_by("signal", "entry", maintain_order=True).head(1))
    return (best.unpivot(index=["signal", "entry", "model", "features"], on=["validation", "test"],
                         variable_name="evaluation", value_name="r2")
            .with_columns(pl.col("signal").replace_strict(SIGNAL_NAMES).alias("signal_name"),
                          pl.col("entry").replace_strict(SIGNAL_MODELS).alias("label"),
                          pl.col("evaluation").replace_strict(dict(zip(["validation", "test"], EVALUATIONS))),
                          pl.col("r2").round(3))
            .sort("signal", "entry"))


def ensemble_signals_chart(t: dict) -> alt.TopLevelMixin:
    df = ensemble_signals_data()
    order = list(SIGNAL_MODELS.values())
    shape = alt.Scale(domain=EVALUATIONS, range=["circle", "diamond"])
    color = alt.Scale(domain=EVALUATIONS, range=[t["series1"], t["series2"]])
    panels = []
    for i, signal in enumerate(SIGNAL_NAMES.values()):
        data = df.filter(pl.col("signal_name") == signal)
        single = data.filter(pl.col("entry") == "best single").row(0, named=True)
        x = alt.X("r2:Q", title="Share of week-to-week variance explained (R²)", scale=alt.Scale(domain=[0, 0.8]),
                  axis=alt.Axis(tickCount=5))
        y = alt.Y("label:N", sort=order, title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=300)
                  if i % 2 == 0 else None)
        tooltip = [alt.Tooltip("signal_name:N", title="Signal"), alt.Tooltip("label:N", title="Model"),
                   alt.Tooltip("model:N", title="Family or combination"), alt.Tooltip("features:N", title="Features"),
                   alt.Tooltip("evaluation:N", title="Scored on"), alt.Tooltip("r2:Q", title="R²", format=".2f")]
        legend = alt.Legend(title=None, orient="top", direction="horizontal") if i == 0 else None
        line = alt.Chart(data).mark_line(color=t["grid"], strokeWidth=2).encode(x="r2:Q", y=y, detail="label:N")
        points = alt.Chart(data).mark_point(size=90, filled=True, opacity=1, stroke=t["surface"], strokeWidth=1).encode(
            x=x, y=y, shape=alt.Shape("evaluation:N", scale=shape, legend=legend),
            color=alt.Color("evaluation:N", scale=color, legend=legend), tooltip=tooltip)
        panels.append(alt.layer(line, points).properties(
            width=(WIDTH - 300) // 2, height=alt.Step(30),
            title=alt.Title(signal, subtitle=f"best single: {single['model']}, features: {single['features']}",
                            fontSize=12, subtitleFontSize=10, anchor="start")))
    return alt.vconcat(alt.hconcat(*panels[:2], spacing=24), alt.hconcat(*panels[2:], spacing=24), spacing=16)


def ensemble_signals_table() -> pl.DataFrame:
    return ensemble_signals_data().select(
        pl.col("signal_name").alias("Signal"), pl.col("label").alias("Model"),
        pl.col("model").alias("Family or combination"), pl.col("features").alias("Features"),
        pl.col("evaluation").alias("Scored on"), pl.col("r2").alias("R²"))


SEARCH_MODELS = {"linear": "Linear, week of year", "ridge": "Ridge", "gradient boosting": "Gradient boosting",
                 "gradient boosting, tuned": "Gradient boosting, tuned", "random forest": "Random forest",
                 "extra trees": "Extra trees", "neural network": "Neural network",
                 "Gaussian process": "Gaussian process", "support vector machine": "Support vector machine",
                 "ridge, then trees": "Ridge, then trees on what it misses",
                 "ridge, then neural network": "Ridge, then a network on what it misses",
                 "stacked, all": "Stacked: all eleven", "stacked: ridge, tuned trees, neural network":
                 "Stacked: ridge, tuned trees, network", "mean of all": "Mean of all eleven",
                 "mean: ridge, tuned trees, neural network": "Mean: ridge, tuned trees, network"}
SEARCH_INPUTS = {"the comparison's": "The comparison's inputs", "more inputs": "More inputs"}


def model_search_data() -> pl.DataFrame:
    return (read("model_search_targets.csv")
            .with_columns(pl.col("model").replace_strict(SEARCH_MODELS).alias("label"),
                          pl.col("inputs").replace_strict(SEARCH_INPUTS).alias("inputs_label"),
                          pl.col("typical_error_pct").round(2).alias("error_pct"),
                          pl.col("rmse_change_pct").round(1).alias("change_pct"),
                          pl.col("rmse_change_pct_low").round(1).alias("low_pct"),
                          pl.col("rmse_change_pct_high").round(1).alias("high_pct")))


def error_axis(values: pl.Series) -> alt.X:
    """A typical-error axis zoomed to the values, with at most about six labels."""
    low, high = math.floor(values.min()), math.ceil(values.max())
    step = 1 if high - low <= 5 else 2 if high - low <= 10 else 4
    return alt.X("error_pct:Q", title="Typical error on held-out months (%)",
                 scale=alt.Scale(domain=[low, high], zero=False),
                 axis=alt.Axis(values=list(range(low, high + 1, step)), labelExpr="datum.value + '%'"))


def model_search_chart(t: dict) -> alt.TopLevelMixin:
    df = model_search_data()
    order = list(SEARCH_MODELS.values())
    inputs = list(SEARCH_INPUTS.values())
    shape = alt.Scale(domain=inputs, range=["circle", "diamond"])
    color = alt.Scale(domain=inputs, range=[t["series1"], t["series2"]])
    panels = []
    for i, target in enumerate(TARGETS):
        data = df.filter(pl.col("target") == target)
        best = data.filter((pl.col("model") == pl.col("reference")) & (pl.col("inputs") == "the comparison's"))
        reference = best.row(0, named=True)
        x = error_axis(data["error_pct"])
        y = alt.Y("label:N", sort=order, title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=300)
                  if i % 2 == 0 else None)
        tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("label:N", title="Model"),
                   alt.Tooltip("inputs_label:N", title="Inputs"),
                   alt.Tooltip("error_pct:Q", title="Typical error (%)", format=".2f"),
                   alt.Tooltip("change_pct:Q", title="Change against the best existing model (%)", format="+.1f"),
                   alt.Tooltip("low_pct:Q", title="95% low (%)", format="+.1f"),
                   alt.Tooltip("high_pct:Q", title="95% high (%)", format="+.1f")]
        legend = alt.Legend(title=None, orient="top", direction="horizontal") if i == 0 else None
        line = alt.Chart(data).mark_line(color=t["grid"], strokeWidth=2).encode(x=x, y=y, detail="label:N")
        points = alt.Chart(data).mark_point(size=70, filled=True, opacity=1, stroke=t["surface"],
                                            strokeWidth=1).encode(
            x=x, y=y, shape=alt.Shape("inputs_label:N", scale=shape, legend=legend),
            color=alt.Color("inputs_label:N", scale=color, legend=legend), tooltip=tooltip)
        rule = alt.Chart(best).mark_rule(color=t["muted"], strokeDash=[4, 3]).encode(x=x)
        subtitle = (f"dashed: the best existing model ({SEARCH_MODELS[reference['reference']].lower()}, "
                    f"{reference['error_pct']:.1f}%)")
        panels.append(alt.layer(rule, line, points).properties(
            width=(WIDTH - 300) // 2, height=alt.Step(18),
            title=alt.Title(target, subtitle=subtitle, fontSize=12, subtitleFontSize=10, anchor="start")))
    return alt.vconcat(alt.hconcat(*panels[:2], spacing=24), alt.hconcat(*panels[2:], spacing=24), spacing=16)


def model_search_table() -> pl.DataFrame:
    return model_search_data().select(
        pl.col("target").alias("Target"), pl.col("label").alias("Model"), pl.col("inputs_label").alias("Inputs"),
        pl.col("error_pct").alias("Typical error on held-out months (%)"),
        pl.col("change_pct").alias("Change against the best existing model (%)"),
        pl.col("low_pct").alias("95% low (%)"), pl.col("high_pct").alias("95% high (%)"))


CHOSEN, NOT_CHOSEN = "Chosen: the lowest error", "Other models"


def model_choice_data() -> pl.DataFrame:
    """Every model of the search with the extra inputs and each target's best model of the first comparison;
    the model with the lowest typical error on held-out months is chosen."""
    df = model_search_data()
    reference = df.filter((pl.col("model") == pl.col("reference")) & (pl.col("inputs") == "the comparison's")) \
        .select("target", pl.col("error_pct").alias("reference_pct"),
                pl.col("reference").replace_strict(SEARCH_MODELS).alias("reference_label"))
    return (df.filter(pl.col("inputs") == "more inputs").join(reference, on="target")
            .with_columns((pl.col("typical_error_pct") == pl.col("typical_error_pct").min().over("target"))
                          .alias("chosen"))
            .with_columns(pl.when("chosen").then(pl.lit(CHOSEN)).otherwise(pl.lit(NOT_CHOSEN)).alias("choice")))


def model_choice_chart(t: dict) -> alt.TopLevelMixin:
    df = model_choice_data()
    color = alt.Scale(domain=[CHOSEN, NOT_CHOSEN], range=[t["series1"], t["axis"]])
    panels = []
    for i, target in enumerate(TARGETS):
        data = df.filter(pl.col("target") == target).sort("typical_error_pct")
        ref = data.row(0, named=True)
        step = next(s for s in (1, 2, 5, 10) if data["error_pct"].max() * 1.15 / s <= 4)
        high = math.ceil(data["error_pct"].max() * 1.15 / step) * step
        x = alt.X("error_pct:Q", title="Typical error on held-out months (%)", scale=alt.Scale(domain=[0, high]),
                  axis=alt.Axis(values=list(range(0, high + 1, step)), labelExpr="datum.value + '%'"))
        y = alt.Y("label:N", title=None, sort=data["label"].to_list(),
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=6, labelLimit=240))
        legend = alt.Legend(title=None, orient="top", direction="horizontal") if i == 0 else None
        bars = alt.Chart(data).mark_bar(height=11, cornerRadiusEnd=4).encode(
            x=x, y=y, color=alt.Color("choice:N", scale=color, legend=legend),
            tooltip=[alt.Tooltip("target:N", title="Target"), alt.Tooltip("label:N", title="Model"),
                     alt.Tooltip("error_pct:Q", title="Typical error (%)", format=".2f")])
        values = alt.Chart(data).mark_text(align="left", dx=4, fontSize=10, color=t["ink2"]).encode(
            x=x, y=y, text=alt.Text("error_pct:Q", format=".2f"))
        rule = alt.Chart(data.head(1)).mark_rule(color=t["muted"], strokeDash=[4, 3]).encode(x="reference_pct:Q")
        subtitle = (f"dashed: best model of the first comparison ({ref['reference_label'].lower()}, "
                    f"{ref['reference_pct']:.1f}%)")
        panels.append(alt.layer(rule, bars, values).properties(
            width=190, height=alt.Step(15),
            title=alt.Title(target, subtitle=subtitle, fontSize=12, subtitleFontSize=10, anchor="start")))
    return alt.vconcat(alt.hconcat(*panels[:2], spacing=30), alt.hconcat(*panels[2:], spacing=30), spacing=20)


def model_choice_table() -> pl.DataFrame:
    return model_choice_data().sort("target", "typical_error_pct").select(
        pl.col("target").alias("Target"), pl.col("label").alias("Model"),
        pl.col("error_pct").alias("Typical error on held-out months (%)"),
        pl.col("chosen").alias("Chosen"))


CHECK_KINDS = {"all weeks": "All weeks", "fully in session": "Fully in session",
               "partly in session": "Partly in session", "out of session": "Out of session",
               "before the pandemic": "Before the pandemic", "after the pandemic": "After the pandemic"}
CHECK_ENTRIES = {"reference": "The comparison's better model", "all": "Stack, all inputs",
                 "the index and the weather detail": "Stack, the index and weather detail",
                 "the weather detail alone": "Stack, weather detail alone (no student calendars)"}


def stack_checks_data() -> pl.DataFrame:
    entry = pl.when(pl.col("model") == "reference").then(pl.lit("reference")).otherwise(pl.col("inputs"))
    return (read("stack_checks_accuracy.csv")
            .filter((pl.col("model") == "reference") | (pl.col("model") == "stacked, all"))
            .with_columns(entry.replace_strict(CHECK_ENTRIES).alias("entry"),
                          pl.col("kind_of_week").replace_strict(CHECK_KINDS).alias("kind"),
                          pl.col("typical_error_pct").round(2).alias("error_pct"),
                          pl.col("change_against_all_pct").round(1).alias("against_all_pct"),
                          pl.col("change_against_all_pct_low").round(1).alias("low_pct"),
                          pl.col("change_against_all_pct_high").round(1).alias("high_pct")))


def stack_checks_chart(t: dict) -> alt.TopLevelMixin:
    df = stack_checks_data()
    entries = list(CHECK_ENTRIES.values())
    shape = alt.Scale(domain=entries, range=["circle", "circle", "square", "diamond"])
    color = alt.Scale(domain=entries, range=[t["muted"], t["series1"], t["series3"], t["series2"]])
    panels = []
    for i, target in enumerate(TARGETS):
        data = df.filter(pl.col("target") == target)
        x = error_axis(data["error_pct"])
        y = alt.Y("kind:N", sort=list(CHECK_KINDS.values()), title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8)
                  if i % 2 == 0 else None)
        tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("kind:N", title="Weeks"),
                   alt.Tooltip("entry:N", title="Model"),
                   alt.Tooltip("error_pct:Q", title="Typical error (%)", format=".2f"),
                   alt.Tooltip("against_all_pct:Q", title="Change against all inputs (%)", format="+.1f"),
                   alt.Tooltip("low_pct:Q", title="95% low (%)", format="+.1f"),
                   alt.Tooltip("high_pct:Q", title="95% high (%)", format="+.1f")]
        legend = alt.Legend(title=None, orient="top", direction="horizontal", columns=2) if i == 0 else None
        points = alt.Chart(data).mark_point(size=60, filled=True, opacity=1, stroke=t["surface"],
                                            strokeWidth=1).encode(
            x=x, y=y, yOffset=alt.YOffset("entry:N", sort=entries, scale=alt.Scale(paddingOuter=0.6)),
            shape=alt.Shape("entry:N", scale=shape, legend=legend),
            color=alt.Color("entry:N", scale=color, legend=legend), tooltip=tooltip)
        panels.append(points.properties(width=(WIDTH - 260) // 2, height=alt.Step(9),
                                        title=alt.Title(target, fontSize=12, anchor="start")))
    return alt.vconcat(alt.hconcat(*panels[:2], spacing=24), alt.hconcat(*panels[2:], spacing=24), spacing=16)


def stack_checks_table() -> pl.DataFrame:
    return stack_checks_data().select(
        pl.col("target").alias("Target"), pl.col("kind").alias("Weeks"), pl.col("entry").alias("Model"),
        pl.col("error_pct").alias("Typical error on held-out months (%)"),
        pl.col("against_all_pct").alias("Change against all inputs (%)"),
        pl.col("low_pct").alias("95% low (%)"), pl.col("high_pct").alias("95% high (%)"))


INTERVAL_METHODS = {"pooled": "From all other months' errors", "by kind of week": "From weeks of the same kind",
                    "by period": "From weeks of the same period",
                    "by kind of week and period": "From weeks of the same kind and period"}


def stack_intervals_data() -> pl.DataFrame:
    return (read("stack_checks_intervals.csv").filter(pl.col("model") == "stacked, all")
            .with_columns(pl.col("method").replace_strict(INTERVAL_METHODS).alias("method_label"),
                          pl.col("kind_of_week").replace_strict(CHECK_KINDS).alias("kind"),
                          (100 * pl.col("level")).round(0).cast(pl.Int64).alias("level_pct"),
                          (100 * pl.col("coverage")).round(1).alias("coverage_pct"),
                          pl.col("half_width_pct").round(1)))


def stack_intervals_chart(t: dict) -> alt.TopLevelMixin:
    df = stack_intervals_data().filter(pl.col("level_pct") == 80)
    methods = list(INTERVAL_METHODS.values())
    shape = alt.Scale(domain=methods, range=["circle", "circle", "square", "diamond"])
    color = alt.Scale(domain=methods, range=[t["muted"], t["series1"], t["series3"], t["series2"]])
    low = math.floor(df["coverage_pct"].min() / 10) * 10
    x = alt.X("coverage_pct:Q", title="Share of weeks inside their 80% interval (%)",
              scale=alt.Scale(domain=[low, 100], zero=False),
              axis=alt.Axis(values=list(range(low, 101, 10)), labelExpr="datum.value + '%'"))
    panels = []
    for i, target in enumerate(TARGETS):
        data = df.filter(pl.col("target") == target)
        y = alt.Y("kind:N", sort=list(CHECK_KINDS.values()), title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8)
                  if i % 2 == 0 else None)
        tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("kind:N", title="Weeks"),
                   alt.Tooltip("method_label:N", title="Interval"),
                   alt.Tooltip("coverage_pct:Q", title="Inside the 80% interval (%)", format=".1f"),
                   alt.Tooltip("half_width_pct:Q", title="Mean half-width (%)", format=".1f"),
                   alt.Tooltip("weeks:Q", title="Weeks")]
        legend = alt.Legend(title=None, orient="top", direction="horizontal", columns=2) if i == 0 else None
        level = alt.Chart(pl.DataFrame({"coverage_pct": [80]})).mark_rule(
            color=t["ink2"], strokeWidth=1, strokeDash=[4, 3]).encode(x=x)
        points = alt.Chart(data).mark_point(size=60, filled=True, opacity=1, stroke=t["surface"],
                                            strokeWidth=1).encode(
            x=x, y=y, yOffset=alt.YOffset("method_label:N", sort=methods, scale=alt.Scale(paddingOuter=0.6)),
            shape=alt.Shape("method_label:N", scale=shape, legend=legend),
            color=alt.Color("method_label:N", scale=color, legend=legend), tooltip=tooltip)
        panels.append(alt.layer(level, points).properties(
            width=(WIDTH - 260) // 2, height=alt.Step(9), title=alt.Title(target, fontSize=12, anchor="start")))
    return alt.vconcat(alt.hconcat(*panels[:2], spacing=24), alt.hconcat(*panels[2:], spacing=24), spacing=16)


def stack_intervals_table() -> pl.DataFrame:
    return stack_intervals_data().select(
        pl.col("target").alias("Target"), pl.col("kind").alias("Weeks"), pl.col("method_label").alias("Interval"),
        pl.col("level_pct").alias("Level (%)"), pl.col("coverage_pct").alias("Weeks inside (%)"),
        pl.col("half_width_pct").alias("Mean half-width (%)"))


EFFECT_GROUPS = {"comparison": "The comparison's linear models, with 95% interval",
                 "search": "The search's models, with the index and weather detail",
                 "stack": "Stacked: all eleven, with 95% interval from refits on drawn months"}
COMPARISON_FAMILIES = {"linear, smooth season": "Comparison: linear, smooth season",
                       "linear, week of year": "Comparison: linear, week of year"}


def stack_effects_data() -> pl.DataFrame:
    """The change in weekly travel from an index of 0 to 1 that each model implies."""
    comparison = (read("model_comparison.csv")
                  .filter((pl.col("model") == "index") & pl.col("family").is_in(list(COMPARISON_FAMILIES))
                          & pl.col("metric").str.starts_with("presence_index_effect_pct"))
                  .pivot(on="metric", index=["target", "family"], values="value")
                  .select("target", pl.col("family").replace_strict(COMPARISON_FAMILIES).alias("label"),
                          pl.lit(EFFECT_GROUPS["comparison"]).alias("group"),
                          pl.col("presence_index_effect_pct").alias("effect_pct"),
                          pl.col("presence_index_effect_pct_low").alias("low_pct"),
                          pl.col("presence_index_effect_pct_high").alias("high_pct")))
    search = (read("stack_effects.csv").filter(pl.col("index") == 1)
              .select("target", pl.col("model").replace_strict(SEARCH_MODELS).alias("label"),
                      pl.when(pl.col("model") == "stacked, all").then(pl.lit(EFFECT_GROUPS["stack"]))
                      .otherwise(pl.lit(EFFECT_GROUPS["search"])).alias("group"),
                      "effect_pct", pl.col("effect_pct_low").alias("low_pct"),
                      pl.col("effect_pct_high").alias("high_pct")))
    return pl.concat([comparison, search]).with_columns(pl.selectors.float().round(1))


def stack_effects_chart(t: dict) -> alt.TopLevelMixin:
    df = stack_effects_data()
    order = [*COMPARISON_FAMILIES.values(), *SEARCH_MODELS.values()]
    groups = list(EFFECT_GROUPS.values())
    color = alt.Scale(domain=groups, range=[t["muted"], t["series1"], t["series2"]])
    shape = alt.Scale(domain=groups, range=["square", "circle", "diamond"])
    panels = []
    for i, target in enumerate(TARGETS):
        data = df.filter(pl.col("target") == target)
        low = math.floor(min(0, data["low_pct"].min(), data["effect_pct"].min()) / 5) * 5
        high = math.ceil(max(data["high_pct"].max(), data["effect_pct"].max()) / 5) * 5
        step = 5 if high - low <= 30 else 10
        scale = alt.Scale(domain=[low, high], zero=False)
        x = alt.X("effect_pct:Q", title="Change in weekly travel, index 0 to 1 (%)", scale=scale,
                  axis=alt.Axis(values=list(range(low, high + 1, step)), labelExpr=SIGNED_PCT))
        y = alt.Y("label:N", sort=order, title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=300)
                  if i % 2 == 0 else None)
        tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("label:N", title="Model"),
                   alt.Tooltip("effect_pct:Q", title="Change, index 0 to 1 (%)", format="+.1f"),
                   alt.Tooltip("low_pct:Q", title="95% low (%)", format="+.1f"),
                   alt.Tooltip("high_pct:Q", title="95% high (%)", format="+.1f")]
        legend = alt.Legend(title=None, orient="top", direction="vertical") if i == 0 else None
        zero = alt.Chart(pl.DataFrame({"effect_pct": [0.0]})).mark_rule(color=t["axis"], strokeWidth=1).encode(x=x)
        bars = alt.Chart(data.filter(pl.col("low_pct").is_not_null())).mark_rule(strokeWidth=2).encode(
            x=alt.X("low_pct:Q", scale=scale), x2="high_pct:Q", y=y,
            color=alt.Color("group:N", scale=color, legend=legend))
        points = alt.Chart(data).mark_point(size=60, filled=True, opacity=1, stroke=t["surface"],
                                            strokeWidth=1).encode(
            x=x, y=y, shape=alt.Shape("group:N", scale=shape, legend=legend),
            color=alt.Color("group:N", scale=color, legend=legend), tooltip=tooltip)
        panels.append(alt.layer(zero, bars, points).properties(
            width=(WIDTH - 300) // 2, height=alt.Step(16), title=alt.Title(target, fontSize=12, anchor="start")))
    return alt.vconcat(alt.hconcat(*panels[:2], spacing=24), alt.hconcat(*panels[2:], spacing=24), spacing=16)


def stack_effects_table() -> pl.DataFrame:
    return stack_effects_data().select(
        pl.col("target").alias("Target"), pl.col("label").alias("Model"),
        pl.col("effect_pct").alias("Change in weekly travel, index 0 to 1 (%)"),
        pl.col("low_pct").alias("95% low (%)"), pl.col("high_pct").alias("95% high (%)"))


FINAL_STEPS = {"subway": "Subway alone", "bikes": "Bluebikes alone", "subway and bikes": "Subway and Bluebikes together",
               "final": "Together, corrected for weekend riders (final)"}
SHARE_PARTS = {"share_summer": "Summer", "share_breaks": "Other breaks"}


def most_who_could_leave() -> float:
    """Every resident college student not living with their parents, as a share of resident students, in weeks
    when every student is out of session (median over those weeks)."""
    weeks = read("students_away_weekly.csv").filter((pl.col("presence_index") == 0)
                                                    & (pl.col("covid_period") == "normal"))
    return float((weeks["max_students_away"] / weeks["resident_students"]).median())


def final_choice_data() -> pl.DataFrame:
    joint = read("joint_population_shares.csv").filter(
        (pl.col("weather_model") == jp.NO_MODEL) & pl.col("signals").is_in(list(FINAL_STEPS))
        & pl.col("parameter").is_in(list(SHARE_PARTS)))
    final = read("population_estimate_shares.csv").with_columns(pl.lit("final").alias("signals"))
    cols = ["signals", "parameter", "estimate", "low", "high"]
    pct = lambda c: (pl.col(c) * 100).round(0).cast(pl.Int64)  # noqa: E731
    return (pl.concat([joint.select(cols), final.select(cols)])
            .with_columns(pl.col("signals").replace_strict(FINAL_STEPS).alias("step"),
                          pl.col("parameter").replace_strict(SHARE_PARTS).alias("part"),
                          (pl.col("signals") == "final").alias("final"), pct("estimate").alias("estimate_pct"),
                          pct("low").alias("low_pct"), pct("high").alias("high_pct"))
            .with_columns(pl.format("{}% ({}–{}%)", "estimate_pct", "low_pct", "high_pct").alias("label"))
            .select("part", "step", "final", "estimate_pct", "low_pct", "high_pct", "label"))


def final_choice_chart(t: dict) -> alt.TopLevelMixin:
    df = final_choice_data()
    most = round(most_who_could_leave() * 100)
    high = max(160, math.ceil(df["high_pct"].max() / 20) * 20)
    order = list(FINAL_STEPS.values())
    kind = alt.Scale(domain=[False, True], range=[t["series1"], t["series2"]])
    panels = []
    for i, part in enumerate(SHARE_PARTS.values()):
        data = df.filter(pl.col("part") == part)
        x = alt.X("estimate_pct:Q", title=f"{part}: share of students out of session who leave (%)",
                  scale=alt.Scale(domain=[0, high]), axis=alt.Axis(tickCount=5, labelExpr="datum.value + '%'"))
        y = alt.Y("step:N", sort=order, title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=300)
                  if i == 0 else None)
        color = alt.Color("final:N", scale=kind, legend=None)
        tooltip = [alt.Tooltip("step:N", title="Estimate"), alt.Tooltip("label:N", title=f"{part}, 95% interval")]
        interval = alt.Chart(data).mark_rule(strokeWidth=3, strokeCap="round").encode(
            x="low_pct:Q", x2="high_pct:Q", y=y, color=color, tooltip=tooltip)
        dots = alt.Chart(data).mark_circle(size=110, opacity=1, stroke=t["surface"], strokeWidth=2).encode(
            x=x, y=y, color=color, tooltip=tooltip)
        # Each value label sits on a halo of the surface colour, so the dashed line breaks behind it.
        label = lambda **style: alt.Chart(data).mark_text(dy=-13, fontSize=10, **style).encode(  # noqa: E731
            x=x, y=y, text="label:N")
        halo = label(color=t["surface"], stroke=t["surface"], strokeWidth=4)
        labels = label(color=t["ink2"])
        limit = alt.Chart(pl.DataFrame({"x": [most], "label": [f"most who could leave ({most}%)"]}))
        rule = limit.mark_rule(color=t["muted"], strokeDash=[4, 3], strokeWidth=1).encode(x="x:Q")
        rule_text = limit.mark_text(align="left", dx=4, baseline="bottom", fontSize=10, color=t["muted"]).encode(
            x="x:Q", y=alt.value(4 * 46), text="label:N")
        panels.append(alt.layer(rule, rule_text, interval, dots, halo, labels).properties(
            width=(WIDTH - 300) // 2, height=alt.Step(46)))
    return alt.hconcat(*panels, spacing=24)


def final_choice_table() -> pl.DataFrame:
    return final_choice_data().select(
        pl.col("part").alias("Break"), pl.col("step").alias("Estimate"),
        pl.col("estimate_pct").alias("Share who leave (%)"), pl.col("low_pct").alias("95% low (%)"),
        pl.col("high_pct").alias("95% high (%)"))


CLOSURE_MODELS = {"linear, smooth season": "Linear, smooth season", "linear, week of year": "Linear, week of year",
                  "gradient boosting": "Gradient boosting", "stacked, all": "Stacked, all eleven"}
CLOSURE_KINDS = {"all weeks": "All weeks", "before the pandemic": "Before the pandemic",
                 "after the pandemic": "After the pandemic"}


def closures_data() -> pl.DataFrame:
    """Typical error of each subway model without and with the closure inputs, and the change between them."""
    return (read("closures_accuracy.csv")
            .filter(pl.col("kind_of_week").is_in(list(CLOSURE_KINDS)))
            .with_columns(pl.col("model").replace_strict(CLOSURE_MODELS).alias("label"),
                          pl.col("kind_of_week").replace_strict(CLOSURE_KINDS).alias("kind"),
                          pl.col("typical_error_without_pct").round(1).alias("without_pct"),
                          pl.col("typical_error_with_pct").round(1).alias("with_pct"),
                          pl.col("change_pct").round(1), pl.col("change_pct_low").round(1).alias("low_pct"),
                          pl.col("change_pct_high").round(1).alias("high_pct")))


def interval_panels(t: dict, df: pl.DataFrame, panels_by: str, panel_order: list[str], rows: str, row_order: list[str],
                    series: str, series_order: list[str], colors: list[str], x_title: str, tooltip: list,
                    columns: int = 2) -> alt.TopLevelMixin:
    """Panels of dots with 95% intervals of a change in error (%), one row per category and an offset per series,
    with a dashed line at no change."""
    low = math.floor(min(df["low_pct"].min(), 0) / 10) * 10
    high = math.ceil(max(df["high_pct"].max(), 0) / 10) * 10
    step = 20 if high - low > 60 else 10  # ticks on multiples of the step, so that 0 is always labelled
    ticks = list(range(math.ceil(low / step) * step, high + 1, step))
    scale = alt.Scale(domain=series_order, range=colors)
    panels = []
    for i, name in enumerate(panel_order):
        data = df.filter(pl.col(panels_by) == name)
        x = alt.X("change_pct:Q", title=x_title, scale=alt.Scale(domain=[low, high], nice=False),
                  axis=alt.Axis(values=ticks, labelExpr=SIGNED_PCT))
        y = alt.Y(f"{rows}:N", sort=row_order, title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=260)
                  if i % columns == 0 else None)
        offset = alt.YOffset(f"{series}:N", sort=series_order, scale=alt.Scale(paddingOuter=0.5))
        color = alt.Color(f"{series}:N", scale=scale, sort=series_order,
                          legend=alt.Legend(title=None, orient="top", direction="horizontal") if i == 0 else None)
        zero = alt.Chart(pl.DataFrame({"x": [0]})).mark_rule(color=t["muted"], strokeDash=[4, 3]).encode(x="x:Q")
        interval = alt.Chart(data).mark_rule(strokeWidth=2, strokeCap="round").encode(
            x="low_pct:Q", x2="high_pct:Q", y=y, yOffset=offset, color=color, tooltip=tooltip)
        dots = alt.Chart(data).mark_circle(size=55, opacity=1, stroke=t["surface"], strokeWidth=1.5).encode(
            x=x, y=y, yOffset=offset, color=color, tooltip=tooltip)
        panels.append(alt.layer(zero, interval, dots).properties(
            width=(WIDTH - 280) // columns, height=alt.Step(11),  # the step of each series within a row
            title=alt.Title(name, fontSize=12, anchor="start")))
    rows_of_panels = [alt.hconcat(*panels[j:j + columns], spacing=24) for j in range(0, len(panels), columns)]
    return alt.vconcat(*rows_of_panels, spacing=16) if len(rows_of_panels) > 1 else rows_of_panels[0]


def closures_chart(t: dict) -> alt.TopLevelMixin:
    df = closures_data()
    models = list(CLOSURE_MODELS.values())
    tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("kind:N", title="Weeks"),
               alt.Tooltip("label:N", title="Model"),
               alt.Tooltip("without_pct:Q", title="Typical error without closures (%)", format=".1f"),
               alt.Tooltip("with_pct:Q", title="Typical error with closures (%)", format=".1f"),
               alt.Tooltip("change_pct:Q", title="Change in error (%)", format="+.1f"),
               alt.Tooltip("low_pct:Q", title="95% low (%)", format="+.1f"),
               alt.Tooltip("high_pct:Q", title="95% high (%)", format="+.1f")]
    return interval_panels(t, df, "target", ["MBTA campus ratio", "MBTA total"], "kind", list(CLOSURE_KINDS.values()),
                           "label", models, [t["muted"], t["series1"], t["series3"], t["series2"]],
                           "Change in held-out error with the closures (%)", tooltip)


def closures_table() -> pl.DataFrame:
    return closures_data().select(
        pl.col("target").alias("Target"), pl.col("kind").alias("Weeks"), pl.col("label").alias("Model"),
        pl.col("without_pct").alias("Typical error without closures (%)"),
        pl.col("with_pct").alias("Typical error with closures (%)"),
        pl.col("change_pct").alias("Change in error (%)"), pl.col("low_pct").alias("95% low (%)"),
        pl.col("high_pct").alias("95% high (%)"))


MISSES_INPUTS = {"trend: a bend every 52 weeks": "Trend, a bend every 52 weeks",
                 "trend: a bend every 26 weeks": "Trend, a bend every 26 weeks",
                 "trend: a bend every 13 weeks": "Trend, a bend every 13 weeks",
                 "trend: the time itself": "Trend: the time (trees)",
                 "snow depth": "Snow depth", "days with snow on the ground": "Days with snow on the ground",
                 "COVID-19 admissions": "COVID-19 hospital admissions"}
MISSES_FAMILIES = {"linear, smooth season": "Linear, smooth season", "linear, week of year": "Linear, week of year",
                   "gradient boosting": "Gradient boosting"}


def misses_data() -> pl.DataFrame:
    """Change in held-out error when each candidate input is added to each family of the comparison."""
    return (read("misses_check.csv").filter(pl.col("input") != "without")
            .with_columns(pl.col("input").replace_strict(MISSES_INPUTS).alias("label"),
                          pl.col("family").replace_strict(MISSES_FAMILIES).alias("family_label"),
                          pl.col("typical_error_pct").round(1).alias("error_pct"),
                          pl.col("change_pct").round(1), pl.col("change_pct_low").round(1).alias("low_pct"),
                          pl.col("change_pct_high").round(1).alias("high_pct"),
                          pl.col("typical_error_winter_2015_pct").round(1).alias("winter_2015_pct"),
                          pl.col("typical_error_january_2022_pct").round(1).alias("january_2022_pct")))


def misses_chart(t: dict) -> alt.TopLevelMixin:
    df = misses_data()
    tooltip = [alt.Tooltip("target:N", title="Target"), alt.Tooltip("family_label:N", title="Family"),
               alt.Tooltip("label:N", title="Input added"),
               alt.Tooltip("change_pct:Q", title="Change in error (%)", format="+.1f"),
               alt.Tooltip("low_pct:Q", title="95% low (%)", format="+.1f"),
               alt.Tooltip("high_pct:Q", title="95% high (%)", format="+.1f"),
               alt.Tooltip("error_pct:Q", title="Typical error with it (%)", format=".1f"),
               alt.Tooltip("winter_2015_pct:Q", title="Winter 2015 (%)", format=".1f"),
               alt.Tooltip("january_2022_pct:Q", title="January 2022 (%)", format=".1f")]
    return interval_panels(t, df, "target", TARGETS, "label", list(MISSES_INPUTS.values()), "family_label",
                           list(MISSES_FAMILIES.values()), [t["series1"], t["series2"], t["series3"]],
                           "Change in held-out error with the input (%)", tooltip)


def misses_table() -> pl.DataFrame:
    return misses_data().select(
        pl.col("target").alias("Target"), pl.col("family_label").alias("Family"), pl.col("label").alias("Input added"),
        pl.col("error_pct").alias("Typical error with it (%)"), pl.col("change_pct").alias("Change in error (%)"),
        pl.col("low_pct").alias("95% low (%)"), pl.col("high_pct").alias("95% high (%)"),
        pl.col("winter_2015_pct").alias("Typical error, winter 2015 (%)"),
        pl.col("january_2022_pct").alias("Typical error, January 2022 (%)"))


POOLED_FITS = {"2022-2025 alone": "Subway, 2022–2025 (the model's years)", "2016-2019 alone": "Subway, 2016–2019",
               "both periods, a k for each": "Subway, both periods, a slope for each",
               "both periods, one k": "Subway, both periods, one slope",
               "subway and bikes": "Subway and Bluebikes, 2022–2025 (the estimate, widened)"}
POOLED_PARTS = {"summer": "Summer", "breaks": "Other breaks"}


def pooled_data() -> pl.DataFrame:
    """Shares away fitted on the subway in each period and both together, and the subway-and-Bluebikes shares the
    estimate uses (before the weekend correction)."""
    pooled = read("population_pooled_shares.csv").filter(
        pl.col("fit").is_in(list(POOLED_FITS)) & pl.col("parameter").is_in(list(POOLED_PARTS)))
    joint = (read("joint_population_shares.csv")
             .filter((pl.col("weather_model") == jp.NO_MODEL) & (pl.col("signals") == "subway and bikes")
                     & pl.col("parameter").is_in(["share_summer", "share_breaks"]))
             .select(pl.col("signals").alias("fit"), pl.col("parameter").str.replace("share_", ""),
                     "estimate", "low", "high"))
    pct = lambda c: (pl.col(c) * 100).round(0).cast(pl.Int64)  # noqa: E731
    return (pl.concat([pooled.select("fit", "parameter", "estimate", "low", "high"), joint])
            .with_columns(pl.col("fit").replace_strict(POOLED_FITS).alias("step"),
                          pl.col("parameter").replace_strict(POOLED_PARTS).alias("part"),
                          (pl.col("fit") == "subway and bikes").alias("estimate_used"),
                          pct("estimate").alias("estimate_pct"), pct("low").alias("low_pct"),
                          pct("high").alias("high_pct"))
            .with_columns(pl.format("{}% ({}–{}%)", "estimate_pct", "low_pct", "high_pct").alias("label")))


def pooled_chart(t: dict) -> alt.TopLevelMixin:
    df = pooled_data()
    most = round(most_who_could_leave() * 100)
    high = max(140, math.ceil(df["high_pct"].max() / 20) * 20)
    order = list(POOLED_FITS.values())
    kind = alt.Scale(domain=[False, True], range=[t["series1"], t["series2"]])
    panels = []
    for i, part in enumerate(POOLED_PARTS.values()):
        data = df.filter(pl.col("part") == part)
        x = alt.X("estimate_pct:Q", title=f"{part}: share of students out of session who leave (%)",
                  scale=alt.Scale(domain=[0, high]), axis=alt.Axis(tickCount=5, labelExpr="datum.value + '%'"))
        y = alt.Y("step:N", sort=order, title=None,
                  axis=alt.Axis(ticks=False, domain=False, labelColor=t["ink2"], labelPadding=8, labelLimit=300)
                  if i == 0 else None)
        color = alt.Color("estimate_used:N", scale=kind, legend=None)
        tooltip = [alt.Tooltip("step:N", title="Fit"), alt.Tooltip("label:N", title=f"{part}, 95% interval")]
        interval = alt.Chart(data).mark_rule(strokeWidth=3, strokeCap="round").encode(
            x="low_pct:Q", x2="high_pct:Q", y=y, color=color, tooltip=tooltip)
        dots = alt.Chart(data).mark_circle(size=110, opacity=1, stroke=t["surface"], strokeWidth=2).encode(
            x=x, y=y, color=color, tooltip=tooltip)
        label = lambda **style: alt.Chart(data).mark_text(dy=-13, fontSize=10, **style).encode(  # noqa: E731
            x=x, y=y, text="label:N")
        limit = alt.Chart(pl.DataFrame({"x": [most], "label": [f"most who could leave ({most}%)"]}))
        rule = limit.mark_rule(color=t["muted"], strokeDash=[4, 3], strokeWidth=1).encode(x="x:Q")
        rule_text = limit.mark_text(align="left", dx=4, baseline="bottom", fontSize=10, color=t["muted"]).encode(
            x="x:Q", y=alt.value(len(order) * 46), text="label:N")
        panels.append(alt.layer(rule, rule_text, interval, dots,
                                label(color=t["surface"], stroke=t["surface"], strokeWidth=4),
                                label(color=t["ink2"])).properties(width=(WIDTH - 320) // 2, height=alt.Step(46)))
    return alt.hconcat(*panels, spacing=24)


def pooled_table() -> pl.DataFrame:
    return pooled_data().select(
        pl.col("part").alias("Break"), pl.col("step").alias("Fit"),
        pl.col("estimate_pct").alias("Share who leave (%)"), pl.col("low_pct").alias("95% low (%)"),
        pl.col("high_pct").alias("95% high (%)"))


SECTION_E = {
    "slug": "e_year_explorer",
    "title": "A year in Greater Boston",
    "intro": "Section E of the Boston Breathes figures: move through an academic year and watch how far the "
             "population of the study area could rise and fall with the universities' calendars. Values come from "
             "data/processed/students_away_weekly.csv and academic_weekly.csv; no model is fitted.",
    "charts": [
        {
            "name": "e15_year_explorer",
            "title": "Explore a year, week by week",
            "question": "How does the population change as the academic year goes by?",
            "notes": ["Choose an academic year and move the week slider, or press Play; clicking a week in either "
                      "chart also selects it. The tiles describe the selected week.",
                      "The light band is the possible range: the upper line takes away only students in university "
                      "housing whose residence halls are closed; the lower line takes away every resident college "
                      "student not living with their parents whose school is out of session.",
                      estimate_note,
                      explorer_calendar_note,
                      explorer_note],
            "controls": explorer_controls, "chart": explorer_chart, "table": explorer_table,
        },
    ],
}

SECTION_F = {
    "slug": "f_model_performance",
    "title": "How well do the models predict?",
    "intro": "Section F of the Boston Breathes figures: each model scored on data it was not fitted on, against a "
             "baseline, the steps to the final shares away, and combinations of models. Values come from "
             "data/processed/population_model_forward.csv, model_comparison.csv, joint_population_shares.csv, "
             "population_estimate_shares.csv, ensemble_targets_accuracy.csv, ensemble_signals_accuracy.csv, "
             "model_search_targets.csv, stack_checks_accuracy.csv, stack_checks_intervals.csv, stack_effects.csv, "
             "closures_accuracy.csv, misses_check.csv and population_pooled_shares.csv.",
    "charts": [
        {
            "name": "f16_population_model_tests",
            "title": "Population model: who leaves, tested on later years",
            "question": "Which version of who leaves best predicts travel in years it was not fitted on?",
            "notes": ["Each version is fitted on earlier years and predicts the weekend subway slopes of later ones "
                      "(Semester Pass measure); the change is in the error against a model in which nobody leaves, "
                      "so lower is better. Bars: the untouched test year, scored once after the version was chosen "
                      "on the validation years. Dots: the four validation runs.",
                      "These comparisons assume students are the same share of weekend riders as of weekday riders. "
                      "Bluebikes riders' ages show they are a larger one near campuses, so the estimate divides the "
                      "estimated fractions by that factor (see the README)."],
            "chart": version_test_chart, "table": version_test_table,
        },
        {
            "name": "f17_travel_models_index",
            "title": "Travel models: what the Student Presence Index adds",
            "question": "Does knowing when students are in session improve predictions of weekly travel?",
            "notes": ["Change in held-out error (RMSE of the logarithm of weekly travel) when the index is added to "
                      "each model family, with each calendar month held out in turn; lower is better. Campus ratio: "
                      "activity in campus zones over activity away from campuses.",
                      "Against a smooth seasonal curve the index carries the whole academic calendar; against a level "
                      "for each week of the year it can only add the calendar's shifts from year to year."],
            "chart": index_gain_chart, "table": index_gain_table,
        },
        {
            "name": "f18_travel_models_accuracy",
            "title": "Travel models: accuracy of each family",
            "question": "Which kind of model predicts weekly travel best?",
            "notes": ["Typical error on held-out months (the RMSE of the logarithm of weekly travel, as a percentage) "
                      "and the share of the week-to-week variance explained (R²), each model family with the Student "
                      "Presence Index, each calendar month held out in turn.",
                      "Gradient-boosted trees fit the Bluebikes campus ratio best but the Bluebikes total worst: trees "
                      "cannot carry the network's growth into a held-out month the way a linear term in network size "
                      "can. The subway models take station closures, which explain most of the MBTA campus ratio."],
            "chart": family_accuracy_chart, "table": family_accuracy_table,
        },
        {
            "name": "f19_final_model",
            "title": "The final estimate: what travel says, then the weekend correction",
            "question": "How many students out of session leave, and how was the final number reached?",
            "notes": ["Each row estimates the share of students out of session who leave the area, with its 95% "
                      "interval: from the subway alone, from Bluebikes alone, and from both together. Students make "
                      "up a larger share of weekend riders than of weekday riders (Bluebikes riders' ages), so "
                      "weekend travel overstates leaving; the bottom row, the estimate used, divides the joint "
                      "shares by that factor (1.26, 95% interval 1.11–1.48), and its interval covers both.",
                      "The dashed line is the most who could leave: every student not living with their parents. "
                      "Intervals reaching above it, or above 100%, go past what is possible; the estimate keeps the "
                      "number of students away within the possible range."],
            "chart": final_choice_chart, "table": final_choice_table,
        },
        {
            "name": "f20_combined_travel_models",
            "title": "Travel models: do combined models predict better?",
            "question": "Does combining the linear model and the trees beat the better of the two?",
            "notes": ["Change in held-out error (RMSE of the logarithm of weekly travel, each calendar month held out "
                      "in turn) of each combination against the better single model for that target, with a 95% "
                      "interval from resampling months; lower is better. The better single model is picked after "
                      "seeing the errors, which favours it; the combinations never see the held-out month.",
                      "Stacked: a weighted mean whose weights are fitted on the training weeks alone. Linear, then "
                      "trees: gradient-boosted trees fitted to what the linear model leaves, so the trees need not "
                      "carry the growth of the network."],
            "chart": ensemble_targets_chart, "table": ensemble_targets_table,
        },
        {
            "name": "f21_combined_signal_models",
            "title": "Weekly signals: do combined models predict better?",
            "question": "Do averages or stacks of eleven model families read the weekly signals better than one?",
            "notes": ["R² of the weekly signals of the population model, each year predicted from the years before it "
                      "(circles: mean of 2023-2025; diamonds: January-September 2026, scored once). For each "
                      "model, the feature set (and for the best single model, the family) that did best on the "
                      "validation years.",
                      "Eleven families: the eight of the travel-model comparison plus additive splines, extra trees "
                      "and a Gaussian process. With one to three years to fit on, the stacking weights and the "
                      "cross-validated choice are noisy; a plain mean is steadier."],
            "chart": ensemble_signals_chart, "table": ensemble_signals_table,
        },
        {
            "name": "f22_model_search",
            "title": "Travel models: more inputs and more models",
            "question": "How far do richer inputs, neural networks and stacks go?",
            "notes": ["Typical error on held-out months (each calendar month held out in turn) of fifteen models, with "
                      "the comparison's inputs (circles) and with more inputs (diamonds): calendar detail, last "
                      "week's weather and the ten largest universities' calendars. Every setting and stacking weight "
                      "is chosen within the training weeks; the dashed line is the best model of the comparison.",
                      "The four combinations were fixed before the full run, after a trial run on the two campus "
                      "ratios, so the totals are their cleaner test; with thirty candidates per target, the best "
                      "single one's lead is partly luck. The table gives each change in error with its 95% interval "
                      "from resampling months."],
            "chart": model_search_chart, "table": model_search_table,
        },
        {
            "name": "f33_model_choice",
            "title": "Choosing the travel model: the lowest error on months it never saw",
            "question": "Which model predicts weekly travel best on data it was not fitted on?",
            "notes": ["Each calendar month is held out in turn, with the week on either side, and predicted by a "
                      "model fitted on the other weeks; the typical error on those months, with the extra inputs. "
                      "Every setting and stacking weight is chosen within the training weeks. For each target the "
                      "model with the lowest error is chosen (blue)."],
            "chart": model_choice_chart, "table": model_choice_table,
        },
        {
            "name": "f23_stack_checks",
            "title": "Travel models: what the student calendars add to the best model",
            "question": "Does the best model still need the student calendars, and in which weeks?",
            "notes": ["Typical error on held-out months of the stack of eleven models with all inputs, with the index "
                      "and the weather detail only, and with the weather detail alone, which has no input from the "
                      "student calendars (the season, holidays, weather and the subway's closures stay); grey: the "
                      "comparison's better model with the index.",
                      "Kinds of week by the Student Presence Index: fully in session at 0.9 or more, out of session "
                      "at 0.1 or less. The table gives the change in error against all inputs with its 95% interval "
                      "from resampling months."],
            "chart": stack_checks_chart, "table": stack_checks_table,
        },
        {
            "name": "f24_stack_intervals",
            "title": "Travel models: do the best model's intervals hold in every kind of week?",
            "question": "How often does the stack's 80% interval contain the week's travel?",
            "notes": ["Each week's interval is the stack's held-out prediction plus or minus the 80th percentile of "
                      "the absolute held-out errors of the other months (without the week on either side), from all "
                      "of them or only from weeks of the same kind, of the same period (before or after the "
                      "pandemic), or both. The dashed line is the level the intervals claim.",
                      "The groupings by period were added after a first run showed the pooled intervals too narrow "
                      "after the pandemic for the subway. The table gives 95% intervals too, and the mean half-width "
                      "of each."],
            "chart": stack_intervals_chart, "table": stack_intervals_table,
        },
        {
            "name": "f25_stack_effects",
            "title": "Travel models: the student effect each model implies",
            "question": "How much more travel does each model predict when every university is in session?",
            "notes": ["Each model's mean prediction over every week with the Student Presence Index set to 1, "
                      "against 0, everything else as observed (its partial dependence on the index); for the "
                      "comparison's linear models, the index's coefficient, the same quantity. The search's models "
                      "are fitted on every week with the index and the weather detail; the subway's models take "
                      "closures.",
                      "An index of 1 in August or 0 in October is never observed, so the flexible models must "
                      "extrapolate there; the trees, which cannot, imply much smaller effects on the totals than "
                      "the linear models. The stack's interval is the middle 95% of 100 refits on calendar months "
                      "drawn with replacement."],
            "chart": stack_effects_chart, "table": stack_effects_table,
        },
        {
            "name": "f26_station_closures",
            "title": "Travel models: what station closures change",
            "question": "How much of the subway models' error do station closures explain?",
            "notes": ["Change in held-out error (RMSE of the logarithm of weekly travel, each calendar month held out "
                      "in turn) when the subway models are given the share of study-area station-days closed each "
                      "week, each station weighted by its usual entries; lower is better, with a 95% interval from "
                      "resampling months. Every subway result in these figures is with closures.",
                      "A station-day counts as closed when its entries fall below half of their usual level. The flag "
                      "finds at least as many days as the 2024 Track Improvement Program planned on every line, and "
                      "also counts gates left open (the fare-free Blue Line in July 2024), a loss of counted entries "
                      "all the same. The table gives each model's typical error without and with closures."],
            "chart": closures_chart, "table": closures_table,
        },
        {
            "name": "f27_remaining_misses",
            "title": "Travel models: can a missing input explain the largest misses?",
            "question": "Do a trend within the year, snow on the ground or COVID-19 waves explain what the models miss?",
            "notes": ["Change in held-out error when each input is added to the comparison's three families with the "
                      "index, with a 95% interval from resampling months; lower is better. Each input was fixed before "
                      "it was run: a trend within the year (time, bending every 52, 26 or 13 weeks; for the trees, the "
                      "time itself), snow depth at Blue Hill Observatory, and confirmed COVID-19 hospital admissions in "
                      "Massachusetts (CDC).",
                      "None is adopted: each helps one or two targets and families and hurts others. With the trend, "
                      "the linear models match the trees on the Bluebikes campus ratio, so the trees' lead there is "
                      "drift within the year. The largest misses, the Omicron wave of January 2022 and the snows of "
                      "February 2015, stay; the table gives the errors in those months."],
            "chart": misses_chart, "table": misses_table,
        },
        {
            "name": "f28_pooled_shares",
            "title": "Population model: do the years before the pandemic agree?",
            "question": "Fitted on 2016-2019 and 2022-2025 together, what share of students out of session leave?",
            "notes": ["The population model's summer-and-breaks version on the subway (Semester Pass measure), fitted on "
                      "2022–2025, the years it uses, on 2016–2019, and on both together with a slope per student for "
                      "each period or one for both; 95% intervals from refitting on calendar months drawn with "
                      "replacement, not widened. Orange: the subway and Bluebikes together in 2022–2025, the shares the "
                      "estimate divides by the weekend factor, with the interval widened as calibrated.",
                      "The two periods agree within chance, and together the intervals narrow. The summer share lands "
                      "on the chosen version (every student not living with their parents, the dashed line); the "
                      "break share is lower than the estimate's, which leans on Bluebikes."],
            "chart": pooled_chart, "table": pooled_table,
        },
    ],
}

SECTIONS = [SECTION_A, SECTION_B, SECTION_C, SECTION_D, SECTION_E, SECTION_F]


def resolve(notes: list) -> list[str]:
    """Notes may be functions, so numbers in them come from the current data."""
    return [n() if callable(n) else n for n in notes]


def spec(chart_fn, mode: str, font: str, title: str | None = None, notes: list[str] | None = None) -> dict:
    t = THEMES[mode]
    chart = chart_fn(t)
    if title:
        lines = [line for note in notes or [] for line in textwrap.wrap(note, 120)]
        chart = chart.properties(title=alt.Title(title, subtitle=lines))
    out = chart.to_dict()
    out["config"] = vega_config(t, font)
    return out


YEAR_COLUMNS = {"Year", "Fall"}  # integers shown without a thousands separator


def table_html(df: pl.DataFrame) -> str:
    head = "".join(f"<th scope='col'>{html.escape(c)}</th>" for c in df.columns)
    body = []
    for row in df.iter_rows():
        cells = []
        for column, v in zip(df.columns, row):
            text = "" if v is None else (f"{v:,}" if isinstance(v, int) and column not in YEAR_COLUMNS else str(v))
            cls = " class='num'" if isinstance(v, (int, float)) and not isinstance(v, bool) else ""
            cells.append(f"<td{cls}>{html.escape(text)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
__LIBS__
<style>
:root { color-scheme: light; __LIGHT__ }
@media (prefers-color-scheme: dark) { :root:where(:not([data-theme="light"])) { color-scheme: dark; __DARK__ } }
:root[data-theme="dark"] { color-scheme: dark; __DARK__ }
body { margin: 0; background: var(--page); color: var(--ink); font: 15px/1.5 __FONT__; }
main { max-width: 860px; margin: 0 auto; padding: 32px 16px 64px; }
h1 { font-size: 24px; margin: 0 0 6px; }
.intro { color: var(--ink2); margin: 0 0 28px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 20px 20px 12px; margin: 0 0 24px; }
.card h2 { font-size: 17px; margin: 0 0 2px; }
.question { color: var(--ink2); margin: 0 0 12px; }
.chart { overflow-x: auto; }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin: 0 0 12px; font-size: 14px; color: var(--ink2); }
.controls label { display: flex; align-items: center; gap: 8px; }
.controls label.week { flex: 1 1 220px; }
.controls input[type=range] { flex: 1; min-width: 120px; accent-color: var(--series1); }
.controls select, .controls button { font: inherit; color: var(--ink); background: var(--surface);
  border: 1px solid var(--axis); border-radius: 6px; padding: 4px 10px; }
.controls button { cursor: pointer; min-width: 5em; }
.controls output { color: var(--ink); font-variant-numeric: tabular-nums; min-width: 9.5em; }
.notes { color: var(--ink2); font-size: 13px; margin: 8px 0; padding-left: 18px; }
details { margin: 8px 0 4px; font-size: 13px; }
summary { cursor: pointer; color: var(--ink2); }
.tablewrap { overflow-x: auto; max-height: 360px; overflow-y: auto; margin-top: 8px; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 4px 10px 4px 0; border-bottom: 1px solid var(--grid); white-space: nowrap; }
th { color: var(--ink2); font-weight: 600; position: sticky; top: 0; background: var(--surface); }
td.num { text-align: right; }
#vg-tooltip-element { background: var(--surface); color: var(--ink); border: 1px solid var(--border);
  border-radius: 6px; box-shadow: 0 2px 8px rgba(0,0,0,0.15); font: 12px/1.4 __FONT__; padding: 6px 8px; }
#vg-tooltip-element table tr td.key { color: var(--ink2); max-width: none; }
#vg-tooltip-element table tr td.value { color: var(--ink); font-weight: 600; }
</style>
</head>
<body>
<main>
<h1>__TITLE__</h1>
<p class="intro">__INTRO__</p>
__CARDS__
</main>
<script type="application/json" id="specs">__SPECS__</script>
<script>
const specs = JSON.parse(document.getElementById("specs").textContent);
function mode() {
  const forced = document.documentElement.getAttribute("data-theme");
  if (forced === "light" || forced === "dark") return forced;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}
// Charts with controls: a year select, whose options list their weeks' dates, a week slider and a play button.
const embedded = {};
function controlsOf(name) { return document.querySelector(".controls[data-chart='" + name + "']"); }
function update(name) {
  const box = controlsOf(name);
  if (!box) return;
  const select = box.querySelector("select"), week = box.querySelector("input[type=range]");
  const dates = JSON.parse(select.selectedOptions[0].dataset.weeks);
  week.max = dates.length;
  const label = "Week of " + dates[week.value - 1];
  box.querySelector("output").textContent = label;
  week.setAttribute("aria-valuetext", label);
  if (!embedded[name]) return;
  const view = embedded[name].view;
  for (const input of box.querySelectorAll("[data-signal]")) view.signal(input.dataset.signal, Number(input.value));
  view.runAsync();
}
function jump(name, item) {
  const box = controlsOf(name), week = item && item.datum && item.datum.week_index;
  if (!box || !week) return;
  box.querySelector("input[type=range]").value = week;
  update(name);
}
for (const box of document.querySelectorAll(".controls")) {
  const name = box.dataset.chart, week = box.querySelector("input[type=range]"), play = box.querySelector("button");
  let timer = null;
  const stop = () => { clearInterval(timer); timer = null; play.textContent = "Play"; };
  const step = () => {
    if (Number(week.value) >= Number(week.max)) return stop();
    week.value = Number(week.value) + 1;
    update(name);
  };
  box.querySelector("select").addEventListener("change", () => update(name));
  week.addEventListener("input", () => update(name));
  play.addEventListener("click", () => {
    if (timer) return stop();
    if (Number(week.value) >= Number(week.max)) { week.value = 1; update(name); }
    play.textContent = "Pause";
    timer = setInterval(step, 400);
  });
  update(name);
}
function render() {
  const m = mode();
  for (const [name, byMode] of Object.entries(specs)) {
    if (embedded[name]) embedded[name].finalize();
    const spec = Object.assign({}, byMode[m], {datasets: byMode.datasets});
    vegaEmbed("#" + name, spec, {actions: false, renderer: "svg", tooltip: {theme: "custom"}}).then(result => {
      embedded[name] = result;
      if (controlsOf(name)) result.view.addEventListener("click", (event, item) => jump(name, item));
      update(name);
    });
  }
}
render();
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", render);
new MutationObserver(render).observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme"]});
</script>
</body>
</html>
"""


def vendor_js(package: str, version: str, member: str) -> str:
    """A library's minified build from its npm tarball, verified and cached."""
    path = VENDOR_DIR / f"{package}-{version}.min.js"
    if not path.exists():
        resp = http.get(f"{NPM_REGISTRY}/{package}/{version}", timeout=60)
        resp.raise_for_status()
        dist = resp.json()["dist"]
        tarball = http.get(dist["tarball"], timeout=120)
        tarball.raise_for_status()
        algo, expected = dist["integrity"].split("-", 1)
        if algo != "sha512" or base64.b64encode(hashlib.sha512(tarball.content).digest()).decode() != expected:
            raise RuntimeError(f"{package} {version}: tarball does not match the registry's sha512")
        with tarfile.open(fileobj=io.BytesIO(tarball.content), mode="r:gz") as tf:
            code = tf.extractfile(f"package/{member}").read().decode("utf-8")
        VENDOR_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(code)
    code = path.read_text()
    if "</script" in code.lower():
        raise ValueError(f"{package} {version} contains '</script' and cannot be embedded")
    return code


def css_vars(t: dict) -> str:
    keys = ["surface", "page", "ink", "ink2", "muted", "grid", "axis", "border", "series1"]
    return " ".join(f"--{k}: {t[k]};" for k in keys)


def build_section(section: dict) -> list[str]:
    FIGURES.mkdir(parents=True, exist_ok=True)
    written, cards, specs = [], [], {}
    for c in section["charts"]:
        notes_text = resolve(c["notes"])
        png = vlc.vegalite_to_png(spec(c["chart"], "light", FONT_PNG, c["title"], notes_text), scale=2)
        (FIGURES / f"{c['name']}.png").write_bytes(png)
        written.append(f"figures/{c['name']}.png")
        by_mode = {m: spec(c["chart"], m, FONT_HTML) for m in THEMES}
        # The data is the same in both themes: store it once and attach it in the page.
        datasets = by_mode["light"].pop("datasets", {})
        if by_mode["dark"].pop("datasets", {}) != datasets:
            raise ValueError(f"{c['name']}: light and dark charts use different data")
        specs[c["name"]] = {"datasets": datasets, **by_mode}
        notes = "".join(f"<li>{html.escape(n)}</li>" for n in notes_text)
        controls = f"<div class='controls' data-chart='{c['name']}'>{c['controls']()}</div>" if "controls" in c else ""
        cards.append(
            f"<section class='card'><h2>{html.escape(c['title'])}</h2>"
            f"<p class='question'>{html.escape(c['question'])}</p>{controls}"
            f"<div class='chart'><div id='{c['name']}' role='img' aria-label='{html.escape(c['title'])}'></div></div>"
            f"<ul class='notes'>{notes}</ul>"
            f"<details><summary>Show the values as a table</summary>"
            f"<div class='tablewrap'>{table_html(c['table']())}</div></details></section>"
        )
    page = (
        PAGE.replace("__TITLE__", html.escape(f"Boston Breathes: {section['title']}"))
        .replace("__INTRO__", html.escape(section["intro"]))
        .replace("__LIGHT__", css_vars(THEMES["light"])).replace("__DARK__", css_vars(THEMES["dark"]))
        .replace("__FONT__", FONT_HTML)
        .replace("__LIBS__", "\n".join(f"<script>/* {p} {v} */\n{vendor_js(p, v, m)}\n</script>" for p, v, m in VENDOR))
        .replace("__CARDS__", "\n".join(cards))
        .replace("__SPECS__", json.dumps(specs, separators=(",", ":")).replace("</", "<\\/"))
    )
    out = FIGURES / f"{section['slug']}.html"
    out.write_text(page)
    written.append(f"figures/{section['slug']}.html")
    return written


def main() -> None:
    for section in SECTIONS:
        for path in build_section(section):
            print(f"Wrote {path}")


if __name__ == "__main__":
    main()
