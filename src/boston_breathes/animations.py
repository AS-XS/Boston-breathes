"""Animated GIFs of the academic year, for the README and for presentations.

  * g29_population_year.gif: the year explorer of figures.py played through the academic year YEAR, one
    frame per week: the week's numbers, the population with its possible range and estimate, and the
    calendars of the ten largest universities.
  * g30_station_map.gif and g31_student_share.gif: what subway stations show when students are away. The
    measurement of population_model.py (2022-2025): each station-week's log entries after a level for each
    station in each year and for each week, so a station is compared with its own average week and with
    what every station shared that week. These are averaged over the weeks of each part of the academic
    year (PARTS). The map colours each station by its weekday entries; the scatter plots weekday and weekend
    entries against the station's share of Semester Pass riders, with the least-squares line. The frames
    between two parts blend them, as a transition.

Each frame is one Vega-Lite chart with a parameter (the week, or the frame) set to its value, drawn by
vl-convert; Pillow joins the frames into a GIF with one shared palette.
"""

import io
import textwrap
from pathlib import Path

import altair as alt
import numpy as np
import polars as pl
import vl_convert as vlc
from PIL import Image

from boston_breathes import figures as fig
from boston_breathes import population_model as pm

YEAR = 2024  # the academic year 2024-25, inside the years of the passenger survey (2022-2025)
SCALE = 1.5  # pixels per chart unit
WEEK_MS = 280  # each week of the year explorer
PART_MS = 1800  # each part of the year
TWEEN_FRAMES = 6  # frames blending one part of the year into the next
TWEEN_MS = 70
END_MS = 1500  # the last frame of the year explorer, before it starts again

# Parts of the academic year: label, months, and the test on the week's share of students out of session.
TERM_MAX_OUT = 0.05  # a term week has at most this share of students out of session
BREAK_MIN = 0.5  # a break week has at least this share of students on a break other than summer
SUMMER_MIN = 0.95  # a summer week has at least this share of students on summer break
PARTS = [
    ("Fall term", [9, 10, 11], "term"),
    ("Thanksgiving week", [11], "break"),
    ("Winter break", [12, 1], "break"),
    ("Spring term", [2, 3, 4], "term"),
    ("Summer", [6, 7, 8], "summer"),
]
DAYS = {"weekday": "Weekdays", "weekend": "Weekends"}
# Stations named on the charts, with the side of the label: the busiest Semester Pass stations.
LABELLED = {"Community College": "left", "Kendall/MIT": "left", "Ruggles": "left", "Harvard": "left",
            "JFK/UMass": "right"}
DEVIATION_DOMAIN = [-40, 40]  # percent; values beyond are drawn at the edge
MAP_FRAME = (-71.15, 42.305, -70.99, 42.395)  # the central stations and campuses: west, south, east, north
FIGURES = fig.FIGURES


def read(name: str, **kwargs) -> pl.DataFrame:
    return pl.read_csv(fig.PROCESSED / name, try_parse_dates=True, **kwargs)


# ------------------------------------------------------------------ frames and GIF


def render(spec: dict, values: dict) -> bytes:
    """The chart drawn with its parameters set to the given values."""
    params = [{**p, "value": values[p["name"]]} if p["name"] in values else p for p in spec["params"]]
    return vlc.vegalite_to_png({**spec, "params": params}, scale=SCALE)


def write_gif(frames: list[bytes], durations: list[int], path: Path) -> None:
    """Frames (PNG) joined into a looping GIF. Every frame uses one palette, taken from a sample of frames, so
    colours do not flicker; frames of different sizes are placed on a canvas of the largest."""
    if len(frames) != len(durations):
        raise ValueError("one duration per frame")
    images = [Image.open(io.BytesIO(f)).convert("RGB") for f in frames]
    width, height = max(i.width for i in images), max(i.height for i in images)
    background = images[0].getpixel((0, 0))
    canvases = []
    for image in images:
        canvas = Image.new("RGB", (width, height), background)
        canvas.paste(image, (0, 0))
        canvases.append(canvas)
    sample = canvases[:: max(1, len(canvases) // 8)]
    strip = Image.new("RGB", (width, height * len(sample)))
    for i, image in enumerate(sample):
        strip.paste(image, (0, i * height))
    palette = strip.quantize(colors=256, method=Image.Quantize.MAXCOVERAGE, dither=Image.Dither.NONE)
    out = [c.quantize(palette=palette, dither=Image.Dither.NONE) for c in canvases]
    out[0].save(path, save_all=True, append_images=out[1:], duration=durations, loop=0, disposal=1)


def chart_spec(chart: alt.TopLevelMixin, t: dict, title: str, subtitle: str) -> dict:
    out = chart.properties(title=alt.Title(title, subtitle=textwrap.wrap(subtitle, 120))).to_dict()
    out["config"] = fig.vega_config(t, fig.FONT_PNG)
    return out


def keep_rows(spec: dict, keep) -> dict:
    """The spec with only the data rows `keep` accepts, so each frame draws faster."""
    return {**spec, "datasets": {k: [r for r in rows if keep(r)] for k, rows in spec["datasets"].items()}}


# ------------------------------------------------------------------ g29 the year, week by week


def population_year() -> tuple[list[bytes], list[int]]:
    t = fig.THEMES["light"]
    weeks = fig.explorer_data().filter(pl.col("fy") == YEAR).sort("week_index")
    name = weeks["academic_year"][0].replace("-", "–")
    spec = chart_spec(fig.explorer_chart(t), t, f"Greater Boston's resident population, week by week: {name}",
                      "The population falls when students leave for breaks and summer, and returns when classes "
                      "start again.")
    spec = keep_rows(spec, lambda r: r.get("fy") == YEAR)
    frames = [render(spec, {"year": YEAR, "week": w}) for w in weeks["week_index"].to_list()]
    return frames, [WEEK_MS] * (len(frames) - 1) + [END_MS]


# ------------------------------------------------------------------ g30, g31 stations by part of the year


def station_parts() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Each station's average deviation in each part of the academic year (percent, weekdays and weekends),
    and each part's average share of students out of session and its number of weeks."""
    inputs = pm.weekly_inputs(read("students_away_weekly.csv"),
                              read("student_presence_weekly.csv", infer_schema_length=None))
    sw = pm.station_weeks(read("mbta_weekly_by_station.csv"), read("mbta_survey_by_station.csv"), inputs,
                          pm.PERIODS["2022-2025"])
    dev = pm.station_deviations(sw)
    month = pl.col("week_start").dt.month()
    tests = {"term": pl.col("out") <= TERM_MAX_OUT, "break": pl.col("breaks") >= BREAK_MIN,
             "summer": pl.col("summer") >= SUMMER_MIN}
    part = pl.lit(None, dtype=pl.Utf8)
    for label, months, kind in reversed(PARTS):
        part = pl.when(month.is_in(months) & tests[kind]).then(pl.lit(label)).otherwise(part)
    weeks = inputs.filter(pl.col("covid_period") == "normal").select(
        "week_start", "out", part.alias("part")).filter(pl.col("part").is_not_null())
    stations = (
        dev.join(weeks, on="week_start").group_by("stop_id", "part")
        .agg(pl.col("weekday", "weekend").mean())
        .with_columns(((pl.col(d).exp() - 1) * 100).alias(d) for d in DAYS)
    )
    summary = (dev.select("week_start").unique().join(weeks, on="week_start")
               .group_by("part").agg(pl.col("out").mean(), pl.len().alias("weeks")))
    return stations, summary


def station_info() -> pl.DataFrame:
    survey = read("mbta_survey_by_station.csv").filter(pl.col("in_study_area"))
    return read("mbta_stations.csv").select("stop_id", "station_name", "lat", "lng", "campus_zone").join(
        survey.select("stop_id", (pl.col("semester_pass_share") * 100).alias("share")), on="stop_id")


def blend(a: float, b: float, s: float) -> float:
    return a + (b - a) * s


def part_frames(stations: pl.DataFrame, summary: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame,
                                                                          pl.DataFrame, list[int]]:
    """Station values, least-squares lines and frame labels for every frame: each part of the year, then
    TWEEN_FRAMES frames easing into the next (the last part eases back into the first)."""
    info = station_info()
    labels = [p[0] for p in PARTS]
    wide = {d: stations.pivot(on="part", index="stop_id", values=d) for d in DAYS}
    keep = wide["weekday"].drop_nulls().join(wide["weekend"].drop_nulls().select("stop_id"), on="stop_id")
    info = info.join(keep.select("stop_id"), on="stop_id").sort("stop_id")
    values = {d: info.select("stop_id").join(wide[d], on="stop_id").sort("stop_id") for d in DAYS}
    x = info["share"].to_numpy()
    out = dict(zip(summary["part"], summary["out"]))
    weeks = dict(zip(summary["part"], summary["weeks"]))
    station_rows, line_rows, frame_rows, durations = [], [], [], []
    line_x = np.linspace(0, 7, 29)
    for i, label in enumerate(labels):
        nxt = labels[(i + 1) % len(labels)]
        for step in range(TWEEN_FRAMES + 1):
            s = 0.5 - 0.5 * np.cos(np.pi * step / (TWEEN_FRAMES + 1))  # ease in and out
            frame = len(durations)
            shown = label if s < 0.5 else nxt
            frame_rows.append({"frame": frame, "part": shown,
                               "out_label": f"{blend(out[label], out[nxt], s):.0%}",
                               "weeks_label": f"{weeks[shown]} weeks, 2022–2025"})
            for d, day in DAYS.items():
                y = blend(values[d][label].to_numpy(), values[d][nxt].to_numpy(), s)
                log_y = np.log1p(y / 100)
                slope = np.polyfit(x, log_y, 1)
                for row, v in zip(info.iter_rows(named=True), y):
                    station_rows.append({**row, "frame": frame, "day": day, "change": round(float(v), 2)})
                line_rows += [{"frame": frame, "day": day, "share": float(lx),
                               "change": float(np.expm1(np.polyval(slope, lx)) * 100)} for lx in line_x]
            durations.append(PART_MS if step == 0 else TWEEN_MS)
    stations_out = pl.DataFrame(station_rows).with_columns(
        pl.col("change").clip(*DEVIATION_DOMAIN).alias("shown"),
        pl.when(pl.col("station_name").is_in(list(LABELLED))).then(pl.col("station_name")).alias("label"),
        pl.col("station_name").replace_strict(LABELLED, default="left").alias("align"))
    return stations_out, pl.DataFrame(line_rows), pl.DataFrame(frame_rows), durations


def tiles(frames: pl.DataFrame, t: dict, width: int) -> alt.LayerChart:
    """The frame's part of the year, share of students out of session, and the weeks averaged."""
    current = alt.Chart(frames).transform_filter("datum.frame == frame")
    layers, x = [], 0
    for label, value, note, w in [("Part of the academic year", "part", "weeks_label", 260),
                                  ("Students out of session", "out_label", None, 220)]:
        style = {"align": "left", "baseline": "top"}
        layers += [
            current.mark_text(fontSize=11, color=t["muted"], **style).encode(
                x=alt.value(x), y=alt.value(0), text=alt.value(label)),
            current.mark_text(fontSize=18, fontWeight=600, color=t["ink"], **style).encode(
                x=alt.value(x), y=alt.value(17), text=f"{value}:N"),
            current.mark_text(fontSize=11, color=t["ink2"], **style).encode(
                x=alt.value(x), y=alt.value(43),
                text=f"{note}:N" if note else alt.value("average of the weeks")),
        ]
        x += w
    return alt.layer(*layers).properties(width=width, height=56)


def change_scale(t: dict) -> alt.Scale:
    """Diverging: fewer entries than the station's average week in orange, more in blue, neutral at zero."""
    return alt.Scale(domain=[DEVIATION_DOMAIN[0], 0, DEVIATION_DOMAIN[1]],
                     range=[t["series2"], t["neutral"], t["series1"]], interpolate="lab")


CHANGE_TITLE = "Entries compared with the station's average week (%)"


def station_map(stations: pl.DataFrame, frames: pl.DataFrame, t: dict) -> alt.VConcatChart:
    layers = fig.map_layers()
    weekday = stations.filter(pl.col("day") == DAYS["weekday"])
    lng0, lat0, lng1, lat1 = MAP_FRAME
    frame_box = {"type": "Feature", "properties": {}, "geometry": {
        "type": "Polygon", "coordinates": [[[lng0, lat0], [lng0, lat1], [lng1, lat1], [lng1, lat0], [lng0, lat0]]]}}
    projection = {"type": "mercator", "fit": frame_box}
    width = fig.WIDTH
    height = round(width * (np.log(np.tan(np.pi / 4 + np.radians(lat1) / 2))
                            - np.log(np.tan(np.pi / 4 + np.radians(lat0) / 2))) / np.radians(lng1 - lng0))
    towns = alt.Chart(alt.Data(values=layers["towns"])).mark_geoshape(strokeWidth=1, clip=True).encode(
        fill=alt.condition("datum.properties.study", alt.value(t["surface"]), alt.value(t["page"])),
        stroke=alt.value(t["grid"])).project(**projection)
    zone = alt.Chart(alt.Data(values=[z for z in layers["zones"]
                                      if z["properties"]["zone"] == fig.ZONE_LABELS["campus"]])).mark_geoshape(
        stroke=None, clip=True, fillOpacity=0.7).encode(
        fill=alt.Fill("properties.zone:N", title=None, scale=alt.Scale(range=[t["neutral"]]),
                      legend=alt.Legend(orient="top-left", symbolOpacity=0.7))).project(**projection)
    current = alt.Chart(weekday).transform_filter("datum.frame == frame")
    dots = current.mark_circle(stroke=t["ink2"], strokeWidth=0.75, opacity=1, clip=True).encode(
        longitude="lng:Q", latitude="lat:Q",
        color=alt.Color("shown:Q", title=CHANGE_TITLE, scale=change_scale(t),
                        legend=alt.Legend(orient="bottom", direction="horizontal", gradientLength=260,
                                          titleLimit=400)),
        size=alt.Size("share:Q", title="Semester Pass riders (%)", scale=alt.Scale(range=[30, 500]),
                      legend=alt.Legend(orient="bottom", direction="horizontal", symbolFillColor=t["neutral"],
                                        symbolStrokeColor=t["ink2"], values=[1, 3, 6])),
    ).project(**projection)
    named = weekday.filter(pl.col("label").is_not_null() & (pl.col("frame") == 0))
    names = [layer for side, dx in [("left", 11), ("right", -11)]
             for layer in fig.halo_text(named.filter(pl.col("align") == side), t, projection, t["ink"],
                                        align=side, dx=dx, fontSize=11, fontWeight=600)]
    panel = alt.layer(towns, zone, dots, *names).properties(
        width=width, height=height,
        title=alt.Title("Weekday entries at each gated subway station", fontSize=12, fontWeight=600,
                        color=t["ink"]))
    return alt.vconcat(tiles(frames, t, width), panel, spacing=18).resolve_scale(
        color="independent", fill="independent", size="independent")


def student_share(stations: pl.DataFrame, lines: pl.DataFrame, frames: pl.DataFrame,
                  t: dict) -> alt.VConcatChart:
    width = (fig.WIDTH - 40) // 2
    x = alt.X("share:Q", title="Riders with a Semester Pass (%)", scale=alt.Scale(domain=[0, 7]),
              axis=alt.Axis(tickCount=7, grid=False))
    y = alt.Y("shown:Q", title=CHANGE_TITLE, scale=alt.Scale(domain=DEVIATION_DOMAIN),
              axis=alt.Axis(tickCount=8, domain=False, ticks=False))
    panels = []
    for day in DAYS.values():
        current = alt.Chart(stations).transform_filter(f"datum.frame == frame && datum.day == '{day}'")
        zero = alt.Chart(pl.DataFrame({"zero": [0]})).mark_rule(color=t["axis"], strokeWidth=1).encode(
            y=alt.Y("zero:Q", title=CHANGE_TITLE, scale=alt.Scale(domain=DEVIATION_DOMAIN)))
        dots = current.mark_circle(size=55, stroke=t["ink2"], strokeWidth=0.75, opacity=1).encode(
            x=x, y=y, color=alt.Color("shown:Q", title=CHANGE_TITLE, scale=change_scale(t), legend=None))
        line = alt.Chart(lines).transform_filter(f"datum.frame == frame && datum.day == '{day}'").mark_line(
            color=t["ink"], strokeWidth=2.5, strokeCap="round", clip=True).encode(
            x=x, y=alt.Y("change:Q", title=CHANGE_TITLE, scale=alt.Scale(domain=DEVIATION_DOMAIN)))
        names = [current.transform_filter(f"datum.label != null && datum.align == '{side}'").mark_text(
            align=side, dx=dx, fontSize=10, color=t["ink2"]).encode(x=x, y=y, text="label:N")
            for side, dx in [("left", 7), ("right", -7)]]
        panels.append(alt.layer(zero, dots, line, *names).properties(
            width=width, height=300,
            title=alt.Title(day, fontSize=12, fontWeight=600, color=t["ink"])))
    return alt.vconcat(tiles(frames, t, fig.WIDTH), alt.hconcat(*panels, spacing=40), spacing=18)


def station_animations() -> dict[str, tuple[list[bytes], list[int]]]:
    t = fig.THEMES["light"]
    stations, lines, frames, durations = part_frames(*station_parts())
    frame = alt.param(name="frame", value=0)
    specs = {
        "g30_station_map": chart_spec(
            station_map(stations, frames, t).add_params(frame), t,
            "Where subway entries fall when students are away",
            "Each dot is a gated subway station, sized by its share of riders with a Semester Pass (sold only "
            "through colleges). Color: weekday entries compared with the station's average week, after removing "
            "the change every station shared that week; the average of each part of the academic year, "
            "2022–2025."),
        "g31_student_share": chart_spec(
            student_share(stations, lines, frames, t).add_params(frame), t,
            "Stations with more student riders lose more entries when students are away",
            "Each dot is a gated subway station; entries compared with the station's average week, after "
            "removing the change every station shared that week (average of each part of the academic year, "
            "2022–2025). On weekdays every student out of session is missing; on weekends, only those who left "
            "the area. The line is the least-squares fit."),
    }
    return {name: ([render(spec, {"frame": f}) for f in range(len(durations))], durations)
            for name, spec in specs.items()}


def main() -> None:
    FIGURES.mkdir(parents=True, exist_ok=True)
    animations = {"g29_population_year": population_year(), **station_animations()}
    for name, (frames, durations) in animations.items():
        path = FIGURES / f"{name}.gif"
        write_gif(frames, durations, path)
        print(f"Wrote figures/{name}.gif ({len(frames)} frames, {path.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
