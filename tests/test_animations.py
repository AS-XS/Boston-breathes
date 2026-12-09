import io

import altair as alt
import polars as pl
from PIL import Image

from boston_breathes import animations as an


def png(color: str, size: tuple[int, int] = (40, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


def test_write_gif_keeps_every_frame_and_its_time(tmp_path):
    path = tmp_path / "a.gif"
    an.write_gif([png("white"), png("orange"), png("navy", (50, 30))], [100, 200, 300], path)
    gif = Image.open(path)
    assert gif.n_frames == 3 and gif.size == (50, 30) and gif.info["loop"] == 0
    durations = []
    for i in range(gif.n_frames):
        gif.seek(i)
        durations.append(gif.info["duration"])
    assert durations == [100, 200, 300]


def test_render_draws_the_frame_its_parameter_names():
    df = pl.DataFrame({"frame": [0, 1], "x": [1, 9]})
    chart = alt.Chart(df).transform_filter("datum.frame == frame").mark_circle(size=200).encode(
        x=alt.X("x:Q", scale=alt.Scale(domain=[0, 10])))
    spec = chart.add_params(alt.param(name="frame", value=0)).to_dict()
    assert an.render(spec, {"frame": 0}) != an.render(spec, {"frame": 1})
    assert an.render(spec, {"frame": 0}) == an.render(spec, {})


def test_each_part_of_the_year_is_shown_as_measured_then_eases_into_the_next():
    stations, summary = an.station_parts()
    assert set(summary["part"]) == {p[0] for p in an.PARTS}
    shown, _, frames, durations = an.part_frames(stations, summary)
    per_part = an.TWEEN_FRAMES + 1
    assert len(durations) == len(an.PARTS) * per_part == frames.height
    for i, (label, _, _) in enumerate(an.PARTS):
        first = i * per_part
        assert durations[first] == an.PART_MS and frames["part"][first] == label
        measured = stations.filter(pl.col("part") == label).select("stop_id", pl.col("weekday").round(2))
        drawn = shown.filter((pl.col("frame") == first) & (pl.col("day") == an.DAYS["weekday"])).select(
            "stop_id", pl.col("change").alias("weekday"))
        assert drawn.sort("stop_id").equals(measured.join(drawn.select("stop_id"), on="stop_id").sort("stop_id"))
