# Boston Breathes: Greater Boston's Population, Week by Week

[![Tests](https://github.com/AS-XS/Boston-breathes/actions/workflows/tests.yml/badge.svg)](https://github.com/AS-XS/Boston-breathes/actions/workflows/tests.yml)

**Video presentation: [watch on YouTube](https://youtu.be/VIDEO_ID)**

The U.S. Census counts college students at the address where they live during the school year. Greater Boston is home to about 228,000 of them, and many leave when their school is on break. This project estimates how many people actually live in the area in each week from 2015 to 2026. It combines the academic calendars of 22 universities, enrollment and housing records, 32.7 million Bluebikes trips, and daily entries at the subway's gated stations.

**Main result.** In a typical mid-summer week about 150,000 students are away, and the population drops by about 8%, from 1.84 million to 1.69 million (July 2019). The lowest point of the year is the week after Christmas, with about 164,000 students away (9% of residents). In an average week of 2019, 3.6% of residents are away.

![Greater Boston's resident population, week by week, through the 2024–25 academic year](figures/g29_population_year.gif)

## Contents

1. [How to Build and Run](#1-how-to-build-and-run)
2. [Tests and the GitHub Workflow](#2-tests-and-the-github-workflow)
3. [Goal and Study Area](#3-goal-and-study-area)
4. [Key Terms](#4-key-terms)
5. [Data Sources](#5-data-sources)
6. [Data Processing](#6-data-processing)
7. [Modeling](#7-modeling)
8. [Visualizations](#8-visualizations)
9. [Results](#9-results)
10. [What the Data Cannot See](#10-what-the-data-cannot-see)
11. [Repository Layout](#11-repository-layout)

---

## 1. How to Build and Run

You need **Python 3.11 or later**, **`make`**, and an internet connection. Run every command from the top folder of the repository.

```bash
git clone https://github.com/AS-XS/Boston-breathes.git
cd Boston-breathes
make install
make test
make figures
```

The cleaned weekly data tables are stored in the repository (`data/processed/`). For this reason, the three commands above reproduce every figure in this report without any downloads.

To rebuild everything from the original public sources, run `make all`, which runs `make data`, `make analysis` and `make figures` in that order:

```bash
make all
```

| Command | What it does | Time |
|---|---|---|
| `make install` | Creates the virtual environment `.venv` and installs the exact package versions in `requirements.txt` | A few minutes |
| `make data` | Downloads every source (about 2 GB) and writes the cleaned weekly tables to `data/processed/` | Long on the first run (mostly downloading); later runs reuse the downloaded files |
| `make analysis` | Fits all models, tests them on held-out data, and writes the estimate, the scenarios and the forecast | About 7 hours on 4 CPU cores |
| `make figures` | Writes the PNG images, the three animated GIFs and the six interactive HTML pages to `figures/` | About 2 minutes |
| `make test` | Runs all tests | Under a minute |

Each step can also run on its own, for example `make population-estimate`. The `Makefile` lists the steps in order, with a comment on what each one does and needs. The long model runs save every finished fit to `data/interim/checkpoints/`. If a run stops, the same command continues where it stopped and gives the same results. Downloads go to `data/raw/` and temporary files to `data/interim/`.

---

## 2. Tests and the GitHub Workflow

`make test` runs 250 tests with [pytest](https://docs.pytest.org/). The workflow file [`.github/workflows/tests.yml`](.github/workflows/tests.yml) runs them on GitHub after every push and every pull request: GitHub starts a new Ubuntu machine with Python 3.11, runs `make install`, then `make test`. The badge at the top of this page shows the result for the latest commit.

The tests focus on the steps where a mistake would change the answer:

| Part of the pipeline | What the tests check |
|---|---|
| Weekly timeline | Weeks are back-to-back Mondays; a week that crosses New Year gets the right year; Massachusetts holidays are included. |
| Academic calendars | Hand-collected calendar rows with wrong dates, duplicates, or an end before its start are rejected; the days in session are counted correctly for each week. |
| Student Presence Index | Students count as away during the COVID-19 lockdown; the week of the March 2020 state of emergency is its own period. |
| Students away | Students who live with their parents are never counted as away; the number of students away always stays inside the possible range. |
| Population model | On made-up data with a known answer, the model finds the true shares again; a held-out month never sees its own weeks or the weeks next to it, so no information leaks from the test data into the fit. |
| Population estimate | The population equals the Census population minus the students away, and its 95% band comes from the model's refits. |
| Long runs | A stopped run reads back its saved fits instead of fitting them again. |
| Animations | Each part of the academic year is drawn exactly as measured before it blends into the next one; every frame and its display time are kept in the GIF. |

---

## 3. Goal and Study Area

> **How does Greater Boston's population change during the year, and how much of that change comes from university students?**

**Study area.** The Inner Core of the Metropolitan Area Planning Council (MAPC): 22 cities and towns (Boston, Cambridge, Somerville, Brookline, Arlington, Belmont, Chelsea, Dedham, Everett, Lynn, Malden, Medford, Melrose, Milton, Needham, Newton, Quincy, Revere, Saugus, Waltham, Watertown and Winthrop). In 2019 it had about 1.84 million residents, and about 228,000 of them were college students. The study follows 627 weeks, from December 29, 2014 to December 28, 2026.

**Approach.** The Census already counts students at their school-year address. Students who leave can therefore only lower the population:

**P<sub>seasonal</sub>(t) = P<sub>Census</sub>(y) − N<sub>away</sub>(t)**

* P<sub>seasonal</sub>(t): the residents who are actually in the area in week t.
* P<sub>Census</sub>(y): the Census Bureau's resident population in year y.
* N<sub>away</sub>(t): the resident college students who are away from the area in week t.

The academic calendars, enrollment, and housing records tell us how many students are **out of session** each week. Bluebikes and subway travel tell us how many of them actually **leave**.

**Goals.**

1. **Estimate the population for every week since 2015**, with a 95% interval.
2. **Show that travel follows the students**: after removing the effects of weather, season, holidays and network growth, weeks with more students in session should have more trips near campuses.
3. **Make the results easy to explore** with interactive charts.

---

## 4. Key Terms

| Term | Meaning |
|---|---|
| In session / out of session | A university is *in session* when classes or exams are running. It is *out of session* during breaks: Thanksgiving, winter break, spring break and summer. |
| Student Presence Index | The share of the area's in-person college students whose school is in session in a given week: 1 when every school is in session, 0 when all are on break. |
| Students away | Resident college students who have left the study area in a given week. |
| Campus zone, away zone | A station is in the *campus zone* when it is within 400 m (about a five-minute walk) of a campus of a university with at least 1,000 students, and in the *away zone* when it is more than 1 km from every campus. |
| Campus ratio | Trips at campus-zone stations divided by trips at away-zone stations. Weather and citywide events affect both zones, so the ratio removes most of their effect and keeps the student part. |
| Regression | A method that finds the line or curve that best connects an outcome (for example, weekly trips) to its inputs (for example, temperature). |
| Slope | How much the outcome changes when an input increases by one unit. |
| Decision tree, gradient boosting | A *decision tree* predicts with a series of yes/no questions ("Is it colder than 5 °C?"). *Gradient boosting* adds many small trees, and each new tree corrects the errors of the trees before it. |
| Combined model (stack) | A model that combines the predictions of several models, using weights learned from the training data. |
| Training data, held-out data | A model learns from *training data*. *Held-out data* are kept away from the model during training and used only to score it, so the score shows how well the model works on data it has never seen. |
| Typical error | The usual size of a prediction error, as a percent of the true value (the root mean squared error of the logarithm of travel, turned back into a percent). |
| 95% interval | A range that contains the true value in 95 of 100 cases. |
| Bootstrap | A way to measure uncertainty: the model is fitted again many times, each time on data drawn at random from the original data (some parts more than once, some not at all), and the spread of the answers shows how uncertain the result is. |
| Semester Pass | A discounted MBTA pass sold only through colleges and universities. The share of a station's riders who use it shows how many of its riders are college students. |

---

## 5. Data Sources

| Source | Years | Used for |
|---|---|---|
| U.S. Census Bureau population estimates | 2010–2025 | The resident population of each town in each year |
| IPEDS, U.S. Department of Education | Through fall 2023 | In-person enrollment and dormitory beds of the 59 colleges in the study area |
| American Community Survey (ACS) and its microdata; 2020 Census; Boston and Cambridge student housing reports | 2015–2024 | How many college students live in each town, and whether they live in university housing, with their parents, or elsewhere |
| Academic calendars of 22 universities, collected by hand from official sources; residence hall break policies | 2014–15 to 2026–27 | Which weeks each university is in session; which residence halls close |
| Bluebikes trip files | 2015 to August 2026 | 32.7 million trips; riders' birth years (published until April 2020) |
| MBTA gated station entries | 2015 to September 2026 | Daily entries at 72 subway stations |
| MBTA System-Wide Passenger Survey (2022–2025 responses) | 2025 | The share of Semester Pass riders at each station |
| NOAA weather at Boston Logan Airport | 2015–2026 | Temperature, rain, snow, wind and heat |
| City of Boston street counts | 2016–2026 | Bicycle and car counts near and far from campuses |
| NOAA snow depth at Blue Hill Observatory; CDC weekly COVID-19 hospital admissions; Boston 311 service requests | 2015–2026 | Tested as extra model inputs and checks |

---

## 6. Data Processing

Each step is one Python module in `src/boston_breathes/` and one `make` target. Every step writes one or more tables to `data/processed/`.

1. **Weekly timeline** (`weeks.py`). Builds Monday-to-Sunday weeks from December 29, 2014 to December 28, 2026 and marks Massachusetts holidays. Every other table is placed on this timeline.
2. **Bluebikes** (`bluebikes.py`, `municipalities.py`, `campus.py`). Downloads every monthly trip file, reads the two file formats Bluebikes has used, and removes trips that appear in two monthly files. It counts trips by station and day, places each station in a town and a campus zone, and counts trips by riders aged 18–24 from their birth year.
3. **Subway** (`mbta.py`). Turns daily gated entries into weekly weekday and weekend entries for each station. It also marks **station closures**: a station-day counts as closed when its entries fall below half of its usual level. The usual level is first adjusted for how the whole system did that day, so holidays and storms do not count as closures.
4. **Universities and enrollment** (`universities.py`). Lists the 59 colleges in the study area with their in-person enrollment (students who do not study only online) and their dormitory beds.
5. **Academic calendars** (`calendars.py`). For 22 universities and every year, stores the first day of classes, each break, and the last day of exams. Each date is marked as *verified* (from an official source) or *estimated* (from the same school's other years). The step then computes the share of each week in session.
6. **Student Presence Index** (`presence.py`). For each college, in-person enrollment times the share of the week in session, summed over all colleges and divided by total enrollment. The 22 universities with collected calendars teach about 90% of the area's in-person students; the other colleges follow the average of the known calendars. The COVID-19 period (March 2020 to summer 2021) is marked separately.
7. **Where students live** (`student_residents.py`, `living_arrangements.py`). Counts the college students living in each town. In 2019, 32% lived in university housing, 17% with their parents, and 51% elsewhere, mostly in rented apartments.
8. **Possible range of students away** (`students_away.py`). The lowest possible number takes away only students whose residence halls close. The highest takes away every resident college student who does not live with their parents and whose school is out of session. In mid-July 2019 the range is 73,420 to 190,056 students (4.0% to 10.3% of residents).
9. **Weather** (`weather.py`). Turns daily NOAA records into weekly values: average temperature, days with rain or snow, hot days and wind.
10. **Passenger survey** (`mbta_survey.py`). Matches 69 of the 72 gated stations to the survey and reads the share of Semester Pass riders at each one. It runs from 0% to 6.6%.
11. **Modeling table** (`modeling_table.py`). Joins everything into one row per week.

---

## 7. Modeling

The project uses two kinds of models that answer two different questions.

* **Travel models** (goal 2): *Does weekly travel follow the students?* They predict weekly travel and measure what the Student Presence Index adds.
* **The population model** (goal 1): *How many students out of session actually leave?* It reads the answer from how travel changes at stations with many student riders.

### 7.1 Travel models

**Targets.** Four weekly measures: the Bluebikes campus ratio, total Bluebikes trips, the subway campus ratio, and total subway entries.

**Inputs.** The Student Presence Index; weather; holidays and the Christmas–New Year week; the number of stations in use; the share of subway station-days closed; a level for each year; and the season.

**Model families.** Each family is fitted with and without the Student Presence Index:

* linear regression with a smooth seasonal curve;
* linear regression with a separate level for each week of the year;
* gradient boosting.

**How they are tested.** Each calendar month is held out in turn, together with one week on each side, and predicted from all the other weeks. Months are used instead of later years because travel levels change a lot between years: the Bluebikes network grew about five times larger, and subway entries are still about a third below 2019.

**A wider search.** Later steps add 24 more inputs (calendar details, last week's weather, and the calendars of the ten largest universities) and eleven model types. Besides the families above, these include ridge regression (linear regression that keeps the slopes small), random forests (many decision trees averaged), neural networks (flexible models built from layers of simple calculations), a support vector machine and a Gaussian process (two other flexible curve-fitting methods). The best results come from **combined models**: a stack of all eleven models for Bluebikes, and the average of ridge regression, tuned gradient boosting and a neural network for the subway.

### 7.2 The population model

**The idea.** Subway stations differ in how many of their riders are college students. When students are gone, stations with more student riders lose more entries. Each week, a regression of station entries on each station's Semester Pass share gives a **slope**: the more negative the slope, the more student riders are missing that week.

**Weekdays and weekends.** On weekdays, every student whose school is out of session stops riding to class, whether they leave the area or stay. On weekends there are no classes, so only the students who left are missing. This gives two equations with the same k:

* weekday slope = c + k × (share of students out of session)
* weekend slope = c′ + k × (share of students away)

The weekday slopes, together with the calendars, measure k: how much the slope changes when students are missing. The weekend slopes then show how many students left. The fit uses the 67 study-area stations in the passenger survey from 2022 to 2025 (209 weeks), and leaves out any station-week with a closed day.

The animation shows this evidence for each part of the academic year, averaged over 2022–2025. During the term, stations with more student riders are busier than in their average week, so the line rises. In summer and on breaks they are quieter, so the line falls, on weekdays and on weekends.

![Stations with more student riders lose more entries when students are away](figures/g31_student_share.gif)

**Choosing who leaves, on years the model did not see.** Five versions of "who leaves when out of session" were compared. Each version was fitted on earlier years and then predicted the weekend slopes of later years:

* *validation*: 2023 from 2022, 2024 from 2022–2023, 2025 from 2022–2024, and 2022–2025 from 2016–2019;
* *test*: January to September 2026 (38 weeks), from 2022–2025, scored once after the version was chosen.

The best version: **every student out of session who does not live with their parents leaves**, which is about 83% of the students out of session.

**Subway and Bluebikes together.** The same model, fitted on the subway and Bluebikes signals together, gives the share of students out of session who leave: **0.83 in summer and 0.91 on other breaks**.

**Weekend correction.** Near campuses, students make up a larger part of weekend riders than of weekday riders. Bluebikes members' birth years (2016–2019) show that this part is **1.26 times** as large on weekends (95% interval 1.11–1.48). Weekend travel therefore makes leaving look 1.26 times larger than it is, so the final shares are 0.83 ÷ 1.26 and 0.91 ÷ 1.26:

> **Students away = resident students × (0.66 × share on summer break + 0.72 × share on other breaks)**

**The 95% intervals** come from a bootstrap: the shares are fitted again 1,000 times on calendar months drawn at random, the spread is widened by 1.4, and each refit is paired with a bootstrap refit of the weekend factor. The widening of 1.4 comes from a **known-truth test**: travel data were simulated from shares chosen in advance, with the same week-to-week noise as the real data, and the model was fitted on them. With the widening, the 95% intervals contained the true summer share 97% of the time and the true break share 96% of the time.

### 7.3 Scenarios and forecast

The fitted model is also run with changed inputs. The **scenarios** take the 2025–26 academic year and change one input at a time. The **forecast** uses the published 2026–27 calendars of all 22 universities.

---

## 8. Visualizations

`make figures` writes six interactive pages and three animated GIFs to `figures/`. Each page is one HTML file that works without an internet connection. Hover over any point to see its value, and open the table under each chart to see all its values. To open a page, click its link, or download the file and open it in any web browser.

| Interactive page | What it shows |
|---|---|
| [**Year explorer**](https://as-xs.github.io/Boston-breathes/figures/e_year_explorer.html) (`e_year_explorer.html`) | One academic year, week by week: choose a year, then move the slider or press Play to watch the population fall and rise with the university calendars |
| [Student presence](https://as-xs.github.io/Boston-breathes/figures/b_student_presence.html) (`b_student_presence.html`) | The Student Presence Index, the typical academic year, and the weekly population with its possible range |
| [Travel and students](https://as-xs.github.io/Boston-breathes/figures/c_activity_vs_presence.html) (`c_activity_vs_presence.html`) | Bluebikes, subway and street counts near campuses compared with the index |
| [Map](https://as-xs.github.io/Boston-breathes/figures/d_map.html) (`d_map.html`) | Campus zones and the Bluebikes and subway stations |
| [Model performance](https://as-xs.github.io/Boston-breathes/figures/f_model_performance.html) (`f_model_performance.html`) | How well every model predicts data it was not fitted on, and how the final estimate was reached |
| [Data overview](https://as-xs.github.io/Boston-breathes/figures/a_data_overview.html) (`a_data_overview.html`) | Which data cover which years; Bluebikes trips; the academic calendars; enrollment |

The animated GIFs play directly in this report and in presentations:

| Animation | What it shows |
|---|---|
| [`g29_population_year.gif`](figures/g29_population_year.gif) (top of this report) | The year explorer played through the 2024–25 academic year, one frame per week |
| [`g30_station_map.gif`](figures/g30_station_map.gif) ([Results](#92-goal-2-travel-follows-the-students)) | A map of weekday entries at every central subway station, for each part of the academic year |
| [`g31_student_share.gif`](figures/g31_student_share.gif) ([Modeling](#72-the-population-model)) | Station entries against the share of student riders, on weekdays and weekends, for each part of the academic year |

The academic calendar repeats with small changes every year. The Student Presence Index falls to zero in summer and in the winter break, and drops partly at Thanksgiving and spring break, when schools take their breaks in different weeks:

![The academic year, one line per year](figures/b6_typical_year.png)

---

## 9. Results

### 9.1 Goal 1: the weekly population

About **66% of students out of session leave in summer** (95% interval 52–82%) and **72% leave on other breaks** (95% interval 41–100%). Applied to every week from 2015 to 2026, this gives the population below.

![Resident population when students leave: possible range and estimate](figures/b7_population_bounds.png)

Key weeks of 2019:

| Week of 2019 | Students in session | Students away (95% interval) | Population (95% interval) |
|---|---|---|---|
| March 11 (spring break at many schools) | 63% | 61,398 (34,995–72,254) | 1,782,221 (1,771,365–1,808,624) |
| July 8 (mid-summer) | 0% | 150,656 (119,876–188,428) | 1,694,078 (1,656,306–1,724,858) |
| November 25 (Thanksgiving) | 29% | 117,055 (66,718–135,180) | 1,723,652 (1,705,527–1,773,989) |
| December 30 (lowest week of the year) | 0% | 163,874 (93,403–189,248) | 1,675,826 (1,650,452–1,746,297) |
| Average week | | 66,753 (3.6% of residents) | |

The pattern is the same in every year outside the COVID-19 period (2015–2019 and 2022–2026):

* In an average week, 64,000 to 69,000 students are away (3.5–3.9% of residents).
* In mid-July, 144,000 to 156,000 students are away (7.8–8.6% of residents).
* In the lowest week of each year, around New Year, 157,000 to 170,000 students are away (8.5–9.4% of residents).

### 9.2 Goal 2: travel follows the students

**Simple comparisons.**

* The Bluebikes campus ratio moves with the Student Presence Index: the median correlation within a year is 0.85 (a correlation of 1 means the two move together perfectly).
* The campus ratio dropped during 77% of 291 university breaks.
* In September, weekday bicycle counts near campuses are 17.5% higher than in June, against 1% higher far from campuses, while car counts change by 3% or less.

![Bluebikes: campus trips per away trip, and the index](figures/c8_bluebikes_ratio.png)

**Subway stations with more student riders lose more entries when students are away.** In summer, the three stations with the largest weekday drops of all 67, Ruggles, JFK/UMass and Community College, are among the five stations with the most Semester Pass riders. Each is about 18% below its average week, after removing the change that every station shared. Across the 67 stations, the summer drop grows with the share of Semester Pass riders (correlation −0.48).

![Where subway entries fall when students are away](figures/g30_station_map.gif)

**Each campus follows its own university's calendar.** A campus-level regression with a level for every week compares campuses in the same week, so weather and citywide events cancel out. With verified calendars, Bluebikes trips at a campus are **21% higher** when its own university is in session (95% interval 15–28%), and subway entries are **11% higher**. Other universities' calendars, used as a comparison, give at most 7%. The effect is largest at residential campuses: Northeastern +46%, MIT +34%.

**Travel models.** All errors below are on held-out months:

| Target | Best model of the first comparison (typical error) | Best combined model (typical error) | Less error | Travel with every school in session, compared with none |
|---|---|---|---|---|
| Bluebikes campus ratio | Gradient boosting (6.3%) | Stack of 11 models (5.4%) | 15% | +15% |
| Bluebikes total | Linear, week of year (13.1%) | Stack of 11 models (10.6%) | 18.5% | +32% |
| Subway campus ratio | Linear, week of year (3.9%) | Average of 3 models (3.7%) | 6.5% | explained by station closures |
| Subway total | Linear, week of year (6.2%) | Average of 3 models (5.2%) | 15% | +25% |

* **The Student Presence Index improves the predictions for three of the four targets.** With every school in session, the linear model with week-of-year levels predicts 15% more Bluebikes trips near campuses relative to the rest, 32% more Bluebikes trips in total, and 25% more subway entries in total.
* **Station closures** are the main driver of the subway campus ratio. With the closures as an input, every model's error falls by 26–39% for the subway campus ratio and by 14–23% for the subway total.

![Travel models: what the Student Presence Index adds](figures/f17_travel_models_index.png)

![Travel models: more inputs and more models](figures/f22_model_search.png)

![Travel models: what station closures change](figures/f26_station_closures.png)

### 9.3 The population model predicts later years

Each version of who leaves was fitted on earlier years and scored on the weekend subway travel of later years. The table shows how much each version reduces the prediction error compared with a model in which nobody leaves (more negative is better):

| Who leaves when out of session | 2023 from 2022 | 2024 from 2022–23 | 2025 from 2022–24 | 2022–25 from 2016–19 | **Test: 2026 from 2022–25** |
|---|---|---|---|---|---|
| Only students in closed residence halls | −8.0% | −12.9% | −10.4% | −11.3% | −13.3% |
| **Every student not living with parents (chosen)** | **−17.6%** | **−24.3%** | **−18.5%** | **−19.2%** | **−19.8%** |

The chosen version was the best in all four validation runs and cut the error by 19.8% on the 2026 test year, about 1.5 times the gain of the closed-halls version.

![Population model: who leaves, tested on later years](figures/f16_population_model_tests.png)

Further evidence for the model:

* **The weekly signal is strong.** From 2022 to 2025, the weekday slope has a correlation of −0.71 with the share of students out of session, and the weekend slope −0.59.
* **COVID-19 as a natural experiment.** Students were sent home in March 2020 and came back in fall 2021. The model never saw those weeks, yet the inputs that record the students' absence predict the 2020 and 2021 subway slopes best, on weekdays and on weekends. In 2021 the weekday error is 34% lower than when nobody is away (2.54 against 3.84).
* **Bluebikes alone agrees.** Fitted on Bluebikes only, the shares are 0.79 for summer and 1.02 for breaks, close to the 0.83 and 0.91 of the subway and Bluebikes together.
* **The known-truth test.** On simulated data with known shares, the estimate is off by at most 7,400 students in an average week (0.4% of residents), and its 95% intervals contain the truth 96–97% of the time.

![The final estimate: what travel says, then the weekend correction](figures/f19_final_model.png)

### 9.4 What if? Scenarios and the 2026–27 forecast

| Change to the 2025–26 year | Result |
|---|---|
| 10% fewer students | The population is lower in every week: by 18,608 during the term, and by 5,239 to 6,346 in summer and around New Year, when many students are already away |
| Every university takes spring break in the same week | 148,514 students are away that week, more than in a summer week (about 145,000), against 57,619 in the busiest spring-break week now |
| The eight schools that taught remotely in fall 2020 do so again | 67,026 students are away in an average fall week instead of 23,466; the population is up to 50,751 lower |

**Forecast for 2026–27.** The published calendars put more spring breaks in the same week: **83,681 students away in the week of March 8, 2027** (95% interval 47,696–98,946), against 57,619 in the busiest week of spring 2026.

### 9.5 Goal 3: interactive exploration

The [year explorer](https://as-xs.github.io/Boston-breathes/figures/e_year_explorer.html) shows any academic year from 2015–16 to 2025–26, week by week, with the calendars of the ten largest universities below the population chart. The other five pages show every chart in this report with hover values and data tables, and three animated GIFs play the year inside this report ([Visualizations](#8-visualizations)).

---

## 10. What the Data Cannot See

The model measures leaving through subway and Bluebikes riders, and it cannot track students who travel by car, taxi or ride-hailing services such as Uber and Lyft, or who only walk. There are no weekly public data on driving or ride-hailing in the study area. The share of students who leave, measured on riders, is applied to every resident college student, however they travel.

---

## 11. Repository Layout

| Path | Contents |
|---|---|
| `Makefile` | Every step, from installing to the figures |
| `src/boston_breathes/` | The Python code: one module per step |
| `tests/` | The tests run by `make test` and GitHub Actions |
| `data/processed/` | The cleaned weekly tables and model results (CSV) |
| `figures/` | PNG images, animated GIFs and the six interactive HTML pages |
| `docs/technical_notes.md` | The full record of every processing decision, model and check |
| `.github/workflows/tests.yml` | The GitHub workflow that runs the tests |
