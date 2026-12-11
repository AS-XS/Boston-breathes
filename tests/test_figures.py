from datetime import date

import polars as pl

from boston_breathes import ensembles as en
from boston_breathes import figures as fig


def test_runs_split_a_flag_into_contiguous_spans():
    df = pl.DataFrame({
        "week_start": [date(2024, 7, 1), date(2024, 7, 8), date(2024, 7, 15), date(2024, 7, 22)],
        "flag": [False, False, True, True],
    })
    assert fig.runs(df, "flag") == [
        (date(2024, 7, 1), date(2024, 7, 14), False),
        (date(2024, 7, 15), date(2024, 7, 28), True),
    ]


def test_coverage_spans_do_not_overlap_within_a_dataset():
    rows = fig.coverage_rows().filter(pl.col("kind") != fig.COUNT_DAY).sort("dataset", "start")
    for _, g in rows.group_by("dataset"):
        starts, ends = g["start"].to_list(), g["end"].to_list()
        assert all(e < s for e, s in zip(ends, starts[1:]))
    # Enrollment after the latest published fall is marked as filled in.
    enrollment = rows.filter(pl.col("dataset") == "IPEDS fall enrollment").sort("start")
    assert enrollment["kind"][-1] == fig.FILLED


def test_calendar_weeks_have_one_state_and_a_reference_year():
    df = fig.calendar_data()
    assert set(df["state"]) <= {fig.IN_SESSION, fig.PARTIAL, fig.BREAK, fig.SUMMER}
    # Every week maps into the reference academic year August 2003 - July 2004.
    assert df["ref_start"].min() >= date(2003, 7, 28) and df["ref_end"].max() <= date(2004, 8, 4)
    # Years with an estimated date are starred, and only those.
    starred = df.filter(pl.col("year_label").str.ends_with("*"))
    assert (starred["estimated_events"] != "none (all verified)").all()


def test_enrollment_keeps_every_student():
    grouped = fig.enrollment_data()
    raw = pl.read_csv(fig.PROCESSED / "enrollment_annual.csv")
    assert grouped["total"].sum() == raw["total"].sum()
    assert grouped["institution"].n_unique() == fig.TOP_N + 1


def test_table_html_escapes_text():
    out = fig.table_html(pl.DataFrame({"Name": ["<b>A & B</b>"], "Value": [1234]}))
    assert "&lt;b&gt;A &amp; B&lt;/b&gt;" in out and "1,234" in out and "<b>" not in out


def test_table_html_shows_years_without_a_thousands_separator():
    out = fig.table_html(pl.DataFrame({"Year": [2019], "Trips": [2019]}))
    assert "<td class='num'>2019</td><td class='num'>2,019</td>" in out


def test_academic_year_columns_place_weeks_on_the_reference_year():
    df = pl.DataFrame({"week_start": [date(2019, 7, 29), date(2019, 12, 30), date(2020, 2, 24)]})
    out = df.with_columns(fig.academic_year_columns())
    # Thursday Aug 1 2019 starts 2019-20; Thursday Jan 2 2020 and Feb 27 2020 stay in it.
    assert out["academic_year"].to_list() == ["2019-20"] * 3
    assert out["ref_start"].to_list() == [date(2003, 7, 29), date(2003, 12, 30), date(2004, 2, 24)]


def test_typical_year_leaves_out_partial_and_covid_years_and_highlights_one():
    df = fig.typical_year_data()
    assert not set(df["academic_year"]) & set(fig.EXCLUDED_YEARS)
    highlighted = df.filter(pl.col("highlight"))["academic_year"].unique()
    assert highlighted.to_list() == [df["academic_year"].max()]


def test_population_bounds_stay_below_the_census_line():
    df = fig.away_data()
    assert (df["min_effective_population"] <= df["max_effective_population"]).all()
    assert (df["max_effective_population"] <= df["census_population"]).all()
    assert set(fig.presence_data()["covid_label"]) == set(fig.COVID_LABELS.values())


def test_correlation_lines_break_at_missing_years():
    df = fig.correlation_data()
    assert set(df["source"]) == set(fig.SOURCES)
    assert df["r"].is_between(-1, 1).all()
    runs = df.with_columns((pl.col("year").diff().fill_null(1) != 1).cum_sum().over("source").alias("run"))
    for (_, _), g in runs.group_by("source", "run"):
        assert (g["year"].diff().drop_nulls() == 1).all()


def test_break_dips_leave_out_mismatched_campuses():
    df = fig.dip_data()
    assert "Tufts University" not in set(df["institution"])
    assert set(df["break"]) <= set(fig.BREAK_ORDER)


def test_street_pairs_are_finite_ratios_for_both_modes():
    df = fig.street_data()
    assert (df["ratio"] > 0).all() and df["ratio"].is_finite().all()
    assert set(df["mode"]) == set(fig.MODES.values())


def test_same_station_joins_records_within_the_distance_chains_included():
    # Northward offsets of about 0 m, 8 m, 16 m and 500 m (1e-5 degrees of latitude is about 1.1 m).
    df = pl.DataFrame({"lat": [42.35, 42.350072, 42.350144, 42.3545], "lng": [-71.06] * 4})
    group = fig.same_station(df).to_list()
    assert group[0] == group[1] == group[2] and group[3] != group[0]


def test_map_stations_are_distinct_and_used():
    import geopandas as gpd
    import numpy as np

    from boston_breathes.municipalities import MA_CRS

    for source in fig.SOURCES:
        df = fig.station_data(source)
        assert df["station_id"].n_unique() == df.height and (df["per_day"] > 0).all()
        assert set(df["zone"]) <= {fig.ZONE_LABELS[z] for z in ("campus", "near", "away")}
        points = gpd.GeoSeries(gpd.points_from_xy(df["lng"].to_list(), df["lat"].to_list()), crs=4326).to_crs(MA_CRS)
        xy = np.c_[points.x, points.y]
        gaps = np.hypot(xy[:, None, 0] - xy[None, :, 0], xy[:, None, 1] - xy[None, :, 1])
        np.fill_diagonal(gaps, np.inf)
        assert gaps.min() > fig.SAME_STATION_M


def test_map_shapes_are_clockwise_and_frame_every_station():
    from shapely.geometry import Point, shape

    from boston_breathes.municipalities import load_towns

    layers = fig.map_layers()
    towns = load_towns().to_crs(4326)
    study = towns[towns["municipality"].isin(fig.STUDY_AREA)].union_all()
    assert shape(layers["frame"]["geometry"]).contains(study)
    for feature in layers["towns"] + layers["zones"]:
        geometry = shape(feature["geometry"])
        for polygon in getattr(geometry, "geoms", [geometry]):
            assert not polygon.exterior.is_ccw
    frame = shape(layers["frame"]["geometry"])
    for source in fig.SOURCES:
        df = fig.station_data(source)
        assert all(frame.contains(Point(x, y)) for x, y in zip(df["lng"], df["lat"]))


def test_town_labels_sit_inside_their_town():
    from shapely.geometry import Point

    from boston_breathes.municipalities import load_towns

    towns = load_towns().to_crs(4326)
    for name, (lat, lng) in fig.TOWN_LABEL_AT.items():
        town = towns[towns["municipality"] == name].geometry.iloc[0]
        assert town.contains(Point(lng, lat)), name


def test_week_of_year_counts_from_the_week_of_the_first_august_thursday():
    df = pl.DataFrame({"week_start": [date(2019, 7, 29), date(2019, 8, 5), date(2020, 7, 27), date(2020, 8, 3)]})
    # Thursdays: Aug 1 2019 (week 1), Aug 8 2019, Jul 30 2020 (the 53rd week of 2019-20), Aug 6 2020.
    assert df.select(fig.week_of_year())["week_index"].to_list() == [1, 2, 53, 1]


def test_explorer_keeps_full_academic_years_with_numbered_weeks():
    df = fig.explorer_data()
    for (_,), g in df.group_by("fy"):
        assert g.sort("week_start")["week_index"].to_list() == list(range(1, len(g) + 1))
        assert len(g) in (52, 53)
    assert (df["min_effective_population"] <= df["max_effective_population"]).all()
    # One value when the range is a single number.
    same = df.filter(pl.col("min_students_away") == pl.col("max_students_away"))
    assert len(same) and (same["away_label"] == same["min_students_away"].map_elements("{:,}".format)).all()


def test_explorer_tiles_span_the_panels_and_controls_list_every_year():
    assert sum(width for *_, width in fig.TILES) == fig.EXPLORER_AXIS + fig.EXPLORER_PLOT
    controls = fig.explorer_controls()
    weeks = fig.explorer_data().group_by("fy").len().sort("fy")
    assert controls.count("<option") == len(weeks)
    assert f"<option value='{weeks['fy'][-1]}'" in controls and controls.count(" selected") == 1


def test_population_data_carries_the_estimate_and_says_when_there_is_none():
    df = fig.away_data()
    normal = df.filter(pl.col("covid_period") == "normal")
    assert (normal["est_population_low"] >= normal["min_effective_population"]).all()
    assert (normal["est_population_high"] <= normal["max_effective_population"]).all()
    covid = df.filter(pl.col("covid_period") != "normal")
    assert set(covid["est_population_text"]) == {fig.NO_ESTIMATE}
    assert normal["est_away_text"].str.contains("–").all()


def test_model_performance_charts_show_every_version_split_and_travel_model():
    versions = fig.version_test_data()
    assert versions.group_by("version_label").len()["len"].to_list() == [5] * len(fig.VERSION_LABELS)
    assert (versions["kind"] == fig.TEST_LABEL).sum() == len(fig.VERSION_LABELS)
    gains = fig.index_gain_data()
    assert set(gains["target"]) == set(fig.TARGETS) and set(gains["family"]) == set(fig.FAMILIES)
    assert len(gains) == len(fig.TARGETS) * len(fig.FAMILIES)
    accuracy = fig.family_accuracy_data()
    assert len(accuracy) == len(gains) and accuracy["r2"].is_between(0, 1).all()
    # The README's typical error is the RMSE of the logarithm as a percentage: 9.3% for this row.
    smooth = accuracy.filter((pl.col("target") == "Bluebikes campus ratio")
                             & (pl.col("family") == "linear, smooth season")).row(0, named=True)
    assert smooth["error_pct"] == 9.3 and smooth["label"] == "9.3% · R² 0.80"


def test_central_estimate_line_breaks_over_the_weeks_without_an_estimate():
    df = fig.away_data()
    # Each run is either all weeks with an estimate or all weeks without one.
    mixed = df.group_by("est_run").agg(pl.col("est_population").is_null().n_unique().alias("kinds"))
    assert mixed["kinds"].max() == 1
    assert df.filter(pl.col("est_population").is_not_null())["est_run"].n_unique() >= 2  # before and after COVID-19


def test_final_model_chart_ends_with_the_shares_the_estimate_uses():
    df = fig.final_choice_data()
    assert len(df) == len(fig.FINAL_STEPS) * len(fig.SHARE_PARTS)
    final = df.filter(pl.col("final"))
    used = pl.read_csv(fig.PROCESSED / "population_estimate_shares.csv")
    assert sorted(final["estimate_pct"]) == sorted((used["estimate"] * 100).round(0).cast(pl.Int64))
    assert 0.8 < fig.most_who_could_leave() < 0.9


def test_combined_model_charts_compare_against_the_best_single_model():
    targets = fig.ensemble_targets_data()
    assert set(targets["target"]) == set(fig.TARGETS)
    combined = targets.filter(pl.col("kind") == "combined")
    assert set(combined["model"]) == set(fig.COMBINED) and len(combined) == len(fig.TARGETS) * len(fig.COMBINED)
    assert (targets.filter(pl.col("model") == pl.col("best_single"))["text"] == "the best single model").all()
    signals = fig.ensemble_signals_data()
    assert len(signals) == len(fig.SIGNAL_NAMES) * len(fig.SIGNAL_MODELS) * len(fig.EVALUATIONS)
    best = signals.filter(pl.col("entry") == "best single")
    assert set(best["model"]) <= set(en.FAMILIES)


def test_model_search_chart_shows_every_model_with_both_sets_of_inputs():
    df = fig.model_search_data()
    assert set(df["label"]) == set(fig.SEARCH_MODELS.values()) and set(df["target"]) == set(fig.TARGETS)
    assert df.group_by("target", "label").len()["len"].to_list() == [len(fig.SEARCH_INPUTS)] * (
        len(fig.TARGETS) * len(fig.SEARCH_MODELS))
    reference = df.filter((pl.col("model") == pl.col("reference")) & (pl.col("inputs") == "the comparison's"))
    assert len(reference) == len(fig.TARGETS) and (reference["change_pct"] == 0).all()


def test_index_example_adds_up_to_the_published_index():
    rows = fig.index_function_data()
    week = fig.presence_data().filter(pl.col("week_start") == fig.INDEX_EXAMPLE_WEEK)
    assert rows.height == fig.INDEX_EXAMPLE_ROWS + 1
    assert round(rows["students_in_session"].sum() / rows["in_person"].sum(), 4) == week["presence_index"].item()


def test_model_choice_picks_the_lowest_error_for_each_target():
    models = fig.model_choice_data()
    chosen = models.filter(pl.col("chosen"))
    assert sorted(chosen["target"]) == sorted(fig.TARGETS)
    for row in chosen.iter_rows(named=True):
        assert row["typical_error_pct"] == models.filter(pl.col("target") == row["target"])["typical_error_pct"].min()
