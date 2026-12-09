# Boston Breathes: Measuring Greater Boston's Seasonal Population

## Project Description

> **How does Greater Boston's effective population change throughout the year, and how much of that variation can be explained by university students?**

**Study area.** The Inner Core of the Metropolitan Area Planning Council (MAPC): 22 cities and towns (Boston, Cambridge, Somerville, Brookline, Arlington, Belmont, Chelsea, Dedham, Everett, Lynn, Malden, Medford, Melrose, Milton, Needham, Newton, Quincy, Revere, Saugus, Waltham, Watertown, and Winthrop) with about 1.85 million residents, of whom about 220,000–230,000 are college students, followed week by week from 2015 to 2026.

**Approach.** The Census already counts students where they live during the school year, so students leaving can only lower the population:

**P<sub>seasonal</sub>(t) = P<sub>Census</sub>(y) − N<sub>students away</sub>(t)**

where P<sub>seasonal</sub>(t) is the resident population present in week t, P<sub>Census</sub>(y) the Census resident population in that year, and N<sub>students away</sub>(t) the resident college students away that week. Academic calendars, enrollment and where students live give how many students are out of session each week; Bluebikes trips and MBTA subway entries give how many of them actually leave. Commuters, tourists and summer-only arrivals are outside the scope.

## Goals

1. **Estimate the seasonal population** week by week since 2015.
2. **Check it against travel records**, after accounting for weather, season, year, holidays, network size and subway station closures, separating students from other riders by campus areas, riders' ages and each university's own calendar.
3. **Show it interactively**: move through any academic year and watch the population rise and fall (`figures/e_year_explorer.html`).

---

## Modeling Methods and Evaluation

This section gives the [models attempted](#models-attempted), [how their performance was tested](#how-performance-was-tested), the [performance](#performance), [the final model](#the-final-model), and [why these features and models](#why-these-features-and-models) were chosen; the population findings are under [Results](#results).

* **Travel models** (goal 2) predict weekly travel and test whether the **Student Presence Index**, the share of the area's students in session each week, improves the prediction.
* **The population model** (goal 1) estimates the weekly population. Travel is its evidence, not its target: how much travel falls at stations with more student riders says how many students left.

**What is validated.** Nobody counts the population each week, so no estimate of it can be checked against observed counts. What is observed, and scored on data the models were not fitted on, is travel: the population model is chosen by how well its versions predict later years' weekend subway travel, and the population is inferred from the best of them. How accurate that inference is in people is shown only on simulated signals with a known truth.

### Models attempted

| Model | Question | Method | Main result |
|---|---|---|---|
| Travel models (`model_comparison.py`) | Does the index improve predictions of weekly travel? | Linear regression with a smooth seasonal curve or week-of-year levels; gradient-boosted trees; each with and without the index | The best model includes the index for three of the four targets; for the subway campus ratio, once closures are in, the index adds nothing |
| Pooled campus model (`campus_panel.py`) | Does each campus follow its own university's calendar? | Fixed-effects regression: a level for every week and for every campus-year | Bluebikes +21%, subway +11% when the own university is in session (verified calendars); other universities' calendars at most +7% |
| Population model (`population_model.py`) | How many students out of session leave? | Weekly slopes of station entries on the station's share of student riders; weekdays fix the scale, weekends measure leaving; six versions of who leaves | Every student not living with parents leaving predicts later years' weekend travel 18–24% better than nobody leaving, 20% on the 2026 test (closed halls only: 8–13%) |
| Model families (`travel_models.py`) | Do flexible models or weather features read the signals better? | Eight families, from linear regression to a neural network; six feature sets | On these signals, linear models do as well as any |
| Combined models (`ensembles.py`) | Do combinations of models predict travel better than the best single one? | Averages; stacking, with weights learned on the training data only; a linear model with trees fitted to what it misses; three more families | Small gains where models disagree; none for the subway signals |
| Model search (`model_search.py`) | How far do more inputs and more flexible models go? | 24 more inputs (calendar detail, last week's weather, the ten largest universities' calendars); tuned trees, neural networks, a Gaussian process, a support vector machine, ridge with trees or a network fitted to what it misses; stacks and means fixed in advance | Combinations of eleven models with the extra inputs: 15% and 18.5% less error for the Bluebikes targets; with closures, 15% for the subway total and 6.5%, within chance, for the subway campus ratio; nothing beats linear regression on the subway signals |
| Best-model checks (`stack_checks.py`) | Does the best model still need the student calendars, where are its errors, and how wide must honest intervals be? | The stack refitted with the index and weather only, and with weather alone (no student calendars); errors by kind of week and period; intervals from the other months' errors | Beyond the average year, the calendars clearly help the Bluebikes campus ratio and the subway total (8.8% and 7.7% more error without them); told about closures, the subway models miss closure weeks far less (36% of the campus ratio's squared error, from 62%); 80% intervals hold in every kind of week and period only when built from errors of the same kind and period |
| Implied student effect (`stack_effects.py`) | How large a student effect does the best model imply? | The stack's predictions with the index set from 0 to 1 (its partial dependence), refitted on drawn months | About the linear models': Bluebikes campus ratio +13% (linear +15%), totals +32% and +16% (+32%, +17%); the models disagree most on the totals |
| Station closures (`closures_check.py`) | What do subway station closures change? | Every subway model takes the share of station-days closed (campus and away), each station weighted by its usual entries; refitted without it | A quarter to two-fifths less error on the subway campus ratio for every model tested, 14–23% on the total; the week-of-year student effect on the subway total rises from +17.7% to +24.7% |
| Remaining misses (`misses_check.py`) | What do the travel models still miss, and does a missing input explain it? | A trend within the year, snow on the ground (Blue Hill Observatory) and Massachusetts COVID-19 hospital admissions (CDC), each added to the comparison's three families | About half of the best model's squared error is whole months off; each input helps one or two targets and hurts others, so none is adopted; the trend shows that the trees' lead on the Bluebikes campus ratio is drift within the year |
| Joint model (`joint_population.py`) | Do the subway and Bluebikes agree? | Shared shares away fitted on both signals; weather removed by each family | Summer share 0.83 (0.69–0.99), breaks 0.91 (0.52–1.28) |
| Known-truth simulation (`population_accuracy.py`) | How accurate is the method in people? | Signals simulated from known shares with the real noise, then refitted | Unbiased; a summer or break week typically off by 12,000–18,000 students |
| Weekend-rider check (`weekend_riders.py`) | Are students the same share of weekend riders as of weekday riders? | Bluebikes members' ages, 2016–2019 | No: near student-heavy campuses their excess is 1.26 times as large on weekends (1.11–1.48); the estimate corrects for it |

The fitted model is also used for **scenarios** (2025–26 with one input changed) and a **forecast** of 2026–27.

### How performance was tested

* **Travel models: held-out months.** Travel levels change far more between years than within them (the Bluebikes network grew fivefold; subway entries are still about a third below 2019), so a model fitted on earlier years cannot predict the level of later ones. Each calendar month is held out in turn, with the week on either side, and predicted from the other weeks; error is the RMSE of the logarithm of weekly travel.
* **Population model and model families: forward in time.** Travel and inputs enter as deviations from their mean over the same year, so years can be compared despite their levels. Each version is fitted on earlier years and scores the weekend travel of later ones against a model in which nobody leaves: 2023 from 2022, 2024 from 2022–2023, 2025 from 2022–2024, and 2022–2025 from 2016–2019 across the COVID-19 gap (validation). January–September 2026 (38 weeks) is the test, scored once after the measure and version were chosen.
* **Uncertainty:** refits on calendar months drawn with replacement, widened by 1.4 so that, on simulated signals, the intervals contained the known truth 94–95% of the time (79–86% before widening). This shows the method can give 95% intervals; it does not prove that the real population is inside them 95% of the time.
* **Evidence not used in fitting:** the COVID-19 absences of 2020–2021, and Bluebikes fitted on its own ([Checks against other evidence](docs/technical_notes.md#checks-against-other-evidence)).

### Performance

All scores are on travel the models were not fitted on.

![Population model versions, tested on later years](figures/f16_population_model_tests.png)

| Who leaves when out of session (Semester Pass measure) | 2023 from 2022 | 2024 from 2022–23 | 2025 from 2022–24 | 2022–25 from 2016–19 | Test: 2026 from 2022–25 |
|---|---|---|---|---|---|
| Only students in closed residence halls | −8.0% | −12.9% | −10.4% | −11.3% | −13.3% |
| **Every student not living with parents (chosen)** | **−17.6%** | **−24.3%** | **−18.5%** | **−19.2%** | −19.8% |
| The same fraction leaves on every break, estimated from travel | −16.7% | −22.5% | −17.7% | −18.7% | **−20.0%** |
| One fraction for summer and another for other breaks, estimated | −15.8% | −20.1% | −17.0% | −18.9% | −19.1% |
| A separate fraction for each kind of break (summer, Thanksgiving, winter, spring), estimated | −13.3% | −20.9% | −16.8% | −18.3% | −18.0% |

* Each row is a guess of who leaves when their school is out of session; "fraction" means the fraction of those students who leave the area, estimated from the earlier years' travel. Change in the error of predicted weekend travel against nobody leaving; in bold, the best version of each run. Every version in which most students leave beats closed halls only in every run. The chosen version was best in all four validation runs and within 0.2 points of the best on the test.

![Travel models: what the Student Presence Index adds](figures/f17_travel_models_index.png)

![Travel models: accuracy of each family](figures/f18_travel_models_accuracy.png)

* No family is best everywhere, so model complexity helps for some targets, not all. Gradient-boosted trees predict the Bluebikes campus ratio best (6.3% typical error, R² 0.90), but the Bluebikes total worst (18.5%), because trees cannot carry the network's growth into a held-out month; the linear models with week-of-year levels predict the other three targets best. Station closures explain most of what moves the near-campus share of subway entries: with them the models explain about 70% of it (R² 0.73, typical error 3.9%), without them about 30% (6.5%); what is left of the students there is small ([Travel Models in Detail](docs/technical_notes.md#travel-models-in-detail)).

![Travel models: do combined models predict better?](figures/f20_combined_travel_models.png)

* **Combining models helps a little, and only where they disagree.** A stack of the linear model and the trees, its weights learned on the training weeks alone, has 2–3% less error than the better of the two for Bluebikes, within chance, and 6% less for the subway total (95% interval 1–11%), where the two models with closures miss different weeks; on the subway campus ratio it matches the linear model. Fitting trees to what the linear model misses is a clear gain on the Bluebikes total (typical error 13.1% to 12.1%), and no gain for the subway. On the weekly signals of the population model, combinations of eleven families at best matched plain linear regression for the subway; for Bluebikes, the mean of all eleven held up better on the 2026 test (R² 0.69 and 0.43 on weekdays and weekends, against 0.62 and 0.34 for the family best on the validation years). Choosing a model by cross-validation did no better than the better single model on the travel targets (at most 0.2% less error) ([Combined models](docs/technical_notes.md#combined-models)).

![Travel models: more inputs and more models](figures/f22_model_search.png)

* **More inputs and combinations of many models cut the error clearly for Bluebikes and the subway total.** With 24 more inputs (calendar detail such as the kind of break and next week's change in the index, last week's weather, and each of the ten largest universities' calendars) and a stack of eleven models, from ridge to neural networks, its weights learned on the training weeks alone, the typical error falls from 6.3% to 5.4% on the Bluebikes campus ratio (15% less error; 95% interval 8–21% less) and from 13.1% to 10.6% on the Bluebikes total (18.5% less; 11–27% less). On the subway, whose models take closures, a plain mean of ridge, the tuned trees and the network does a little better than the stack: from 6.2% to 5.2% on the subway total (15% less; 10–21% less) and from 3.9% to 3.7% on the campus ratio (6.5% less, within chance); without closures, the stack's subway gains were within chance. No single model was best on all four targets: a neural network was the best single model for the Bluebikes campus ratio and middling for the subway campus ratio. The extra inputs help the flexible models on most targets, do little for the linear model, and make some models worse. A trial run on the two campus ratios came before the combinations were fixed, so the totals are their cleaner test.
* **On the population model's weekly signals, more flexible models add nothing for the subway**: plain linear regression on its own inputs stayed best on the validation years (R² 0.48 on weekdays, 0.34 on weekends), though some models with more inputs did better on the 2026 weekday test (up to 0.59 against 0.55). For Bluebikes, the inputs matter more than the model: on weekdays, 0.70 on the validation years at best and 0.69 for linear regression with the same weather and calendar inputs, against 0.62 with the population model's own. None of this changes the population estimate, which reads the shares away from straight-line slopes of these signals ([Model search](docs/technical_notes.md#model-search)).

![Travel models: what the student calendars add to the best model](figures/f23_stack_checks.png)

* **Beyond the average year, the student calendars clearly help the best model for the Bluebikes campus ratio and the subway total.** Refitted without any input from the calendars, keeping the season, the stack has 8.8% more error on the Bluebikes campus ratio (95% interval 4–16%), 14% more in weeks partly in session and 18% more after the pandemic, and 7.7% more on the subway total (2–14%), about half of its gain over the comparison's model; on the other two targets, 0.5–1.0% more, within chance. Before the subway models took closures, the subway total's was 2.5%, within chance. The academic calendar repeats every year, so the week of the year carries most of it, as in the comparison, where the index improved the week-of-year model by at most 5.4%. That is why the population model reads students from comparisons within the same week: stations with more student riders against the rest, and weekdays against weekends. The index carries what the calendars add: the calendar detail and the ten universities' calendars add nothing beyond it.

![Travel models: what station closures change](figures/f26_station_closures.png)

* **Station closures for track work were the subway models' largest miss, and the models now take them.** Given the share of station-days closed each week, each station weighted by its usual entries, every model's error falls by a quarter to two-fifths on the subway campus ratio (the stack's from 6.0% to 3.8%) and by 14–23% on the subway total (from 7.0% to 5.3%), more than all the extra inputs and models together; the week-of-year model's student effect on the subway total rises from +17.7% to +24.7%, because closures fell in weeks with more students than usual. Without the closures, the tenth of weeks with the most closed station-days held 62% of the stack's squared error on the subway campus ratio and 38% on the total; with them, 36% and 18%. The flag behind the share finds at least as many days as the 2024 Track Improvement Program planned on every line; it also counts gates left open, as on the fare-free Blue Line in July 2024, a loss of counted entries all the same. The population model already leaves out station-weeks with a closed day ([Station closures](docs/technical_notes.md#station-closures)).

![Travel models: do the best model's intervals hold in every kind of week?](figures/f24_stack_intervals.png)

* **Honest intervals for weekly travel need errors from the same kind of week and period.** Intervals built from the other months' held-out errors contain 80% of all weeks, as they claim, but only 70–74% of the subway's weeks after the pandemic (68–72% before the models took closures), 72% of the Bluebikes campus ratio's weeks before the pandemic, and 72–75% of the weeks partly in session for three of the four targets. Built from the errors of weeks of the same kind (in session, partly, out of session) and period (before or after the pandemic), they contain 80–83% of the weeks of every kind and period (95–96% for 95% intervals), for intervals at most 13% wider (the prediction within about 4% for the subway campus ratio, 6% for the subway total, 6.5% for the Bluebikes campus ratio and 11% for the Bluebikes total). The grouping by period was chosen after a first run, so this is not an independent test ([Best-model checks](docs/technical_notes.md#best-model-checks)).

![Travel models: the student effect each model implies](figures/f25_stack_effects.png)

* **The best model implies a student effect close to the linear models'.** With every university in session against none, the stack predicts 12.6% more Bluebikes travel at campus stations relative to the rest (refits on drawn months vary it by about ±3 points), and 31.6% more Bluebikes trips and 20.1% more subway entries in all (15.9% in the run before the subway models took closures), against 15.0%, 31.6% and 24.7% (17.7% without closures) for the comparison's week-of-year model; the subway campus ratio moves little in either. The models disagree most on the totals, where the trees, which can only repeat values they have seen, imply as little as 4.3% ([The student effect the best model implies](docs/technical_notes.md#the-student-effect-the-best-model-implies)).

![Travel models: can a missing input explain the largest misses?](figures/f27_remaining_misses.png)

* **What the travel models still miss are episodes, not a missing input.** About half of the best model's squared error is whole months off, the largest the Omicron wave of January 2022 (17% of the subway total's) and Boston's snowiest month, February 2015 (21% of the Bluebikes total's). One miss was a mislabelled week: the week of the March 2020 state of emergency, when subway entries fell by a quarter, is now left out with the COVID-19 weeks (it was found from the misses, so this is not an independent test). Three inputs tried for the rest each helped one or two targets and hurt others, so none was adopted: Massachusetts COVID-19 hospital admissions explain January 2022 for the subway campus ratio but not for the total; snow depth helps the Bluebikes total a little and leaves winter 2015 about 30% off; a trend within the year lets the linear models match the trees on the Bluebikes campus ratio, so the trees' lead there is drift within the year ([The remaining misses](docs/technical_notes.md#the-remaining-misses)).

### The final model

The population estimate takes the shares of students out of session who leave, fitted on the subway and Bluebikes together, and divides them by the weekend factor:

1. **Most students out of session leave.** The versions of who leaves in which most do predict later years' travel far better than closed residence halls only (table above).
2. **The subway and Bluebikes together** put the share at 83% in summer and 91% on other breaks, at or above what the chosen version assumes (every student not living with parents, about 83%), with narrower intervals than either signal alone.
3. **Weekend correction.** Near campuses, students are a larger share of weekend riders than of weekday riders (1.26 times, from Bluebikes members' ages), so weekend travel overstates leaving by that factor. Travel alone cannot tell this apart from more students leaving (66% × 1.26 predicts the same travel as 83%), so this step rests on the riders' ages, not on the prediction tests. Divided by the factor: **66% in summer (95% interval 52–82%) and 72% on other breaks (41–107%)**. A share above about 83% means every student who could leave does, so the top of the breaks interval is all of them.

![The final estimate: what travel says, then the weekend correction](figures/f19_final_model.png)

![Population model: do the years before the pandemic agree?](figures/f28_pooled_shares.png)

Fitted on the subway in 2016–2019 and 2022–2025 together, the shares agree with those of 2022–2025 within chance and the intervals narrow: the summer share (82%) lands on the chosen version, while the break share (71%) is lower than the subway and Bluebikes together put it, so the estimate's break share leans on Bluebikes ([Limits](#limits)).

**Students who walk, drive, or take a taxi or Uber.** The model does not need to see how each student travels. Subway and Bluebikes riders are a sample: how much travel falls at stations with more student riders measures what fraction of the student riders are missing, not how many students there are. That fraction is then applied to every resident college student out of session, counted from enrollment, where students live and the calendars, however they get around. This assumes students who walk, drive or use ride-hailing leave at the same rate as those who ride the subway or Bluebikes; there are no weekly public data on driving or ride-hailing to check it. Students who live with their parents (17%) are assumed to stay.

### Why these features and models

* **The Student Presence Index** is enrollment times the share of each week the university is in session, from the calendars of 22 universities (93% of in-person students). Universities break at different times and their dates move between years, which is what lets the index be told apart from the seasons.
* **Controls** remove what moves travel apart from students: weather (temperature, rain, snow, heat), holidays and the Christmas–New Year week, network size, subway station closures, year levels and season. Without the Christmas–New Year flag the index took credit for the citywide slowdown (total Bluebikes trips +47% instead of +29%).
* **Comparisons within the same week** (campus areas against the rest, stations against each other) cancel the weather and citywide events that hit every station alike.
* **Weekdays against weekends:** on weekdays every student out of session stops going to class; on weekends only those who left are missing. That difference is what identifies leaving.
* **The Semester Pass share of riders** (sold through universities) was chosen among three survey measures of student riders on the validation years: it gave the largest gain (20% on average, against 14% and 11%).
* **Linear models** were kept because they predicted later years as well as the flexible families with 50 to 150 training weeks, and their coefficients can be read. The trees fit the campus ratios best but the totals worst, because they cannot carry the networks' growth into a held-out month.

---

## Results

The population is estimated from travel, not counted: the numbers below are what the best-validated model infers, with intervals whose 95% coverage was shown on simulated data (see [Limits](#limits)).

![Resident population when students leave: possible range and estimate](figures/b7_population_bounds.png)

1. **When students are here.** The Student Presence Index gives the share of the area's students in session each week (figures B5 and B6).
2. **How many could leave.** Between the students whose residence halls close and every resident college student not living with their parents: 73,000–190,000 in summer 2019 (4.0–10.3% of residents) (figure B7, light band).
3. **Travel follows the students.** The near-campus share of Bluebikes trips moves with the index (median correlation within a year 0.85) and dropped in 77% of 291 university breaks; in September, weekday bicycle counts near campuses are 17.5% above June, against 1% elsewhere, while car counts barely change. The effect is largest at residential campuses (Northeastern +46%, MIT +34%) and absent downtown ([Pooled campus model](docs/technical_notes.md#pooled-campus-model)).
4. **How many actually leave.** About 66% of students out of session leave in summer (95% interval 52–82%) and 72% on other breaks (41% to all). In 2019: about 151,000 students away in mid-July (120,000–188,000), 61,000 in a spring-break week, 117,000 at Thanksgiving and 164,000 in the week after Christmas, the year's low point; 67,000 on average (3.6% of residents) (figure B7, dark band; [Population model](docs/technical_notes.md#population-model)).
5. **Checks the model was not built from.** The absences of COVID-19 show in 2020–2021 travel, and Bluebikes, fitted on its own, also finds most students leaving ([Checks against other evidence](docs/technical_notes.md#checks-against-other-evidence)).
6. **What if.** With 10% fewer students, the term-time population is about 19,000 lower and the summer one about 6,000; if every spring break fell in the same week, about 149,000 students would be away that week, more than in summer; a remote fall term like 2020's would keep about 51,000 away every fall week ([Scenarios](docs/technical_notes.md#scenarios)).
7. **Forecast for 2026–27.** Like 2025–26, except that spring breaks bunch more: about 84,000 students away in the busiest week of March 2027, against 58,000 in 2026 ([Forecast](docs/technical_notes.md#forecast)).

### Limits

* **The weekend correction was measured on Bluebikes only.** Near campuses, students are a larger share of weekend riders than of weekday riders (members aged 18–24, 2016–2019: 1.26 times, 95% interval 1.11–1.48), so the shares read from weekend travel are divided by that factor. The subway could not be tested: if only Bluebikes needed the correction, about 164,000 rather than 151,000 students were away in mid-July 2019; with no correction at all, about 190,000, just above the band. Riders aged 18–24 also include young people who are not students.
* **The 95% intervals are calibrated on simulated data, not checked against the real population**, since nobody counts it each week: on simulated signals they contained the truth 94–95% of the time after widening. That holds only if the model, with its weekend correction, is right.
* **Travel pins down the shares over many weeks, not a single week**: read week by week, it misses the estimate by about ±89,000 students.
* **The share leaving on breaks other than summer is the least certain number** (72%, 95% interval 41% to all), and it leans on Bluebikes: the subway alone, fitted on 2016–2019 and 2022–2025 together, puts it at about 56% (its interval a third narrower than on 2022–2025 alone), while it confirms the summer share (0.82 against the chosen 0.83). The two periods agree within chance ([Population model](docs/technical_notes.md#population-model)).
* **One test year, one survey measure.** The test is January–September 2026, and the result rests on the Semester Pass measure: with the other two survey measures, 2026 shows little or no gain.
* **Scope.** Only resident college students who leave are counted, not visitors, commuters or summer arrivals. Students who walk, drive or use ride-hailing are assumed to leave at the same rate as subway and Bluebikes riders: no weekly public data exist for driving or ride-hailing, and Boston's 311 requests carry no student signal.
* **Calendars and COVID-19.** Several smaller colleges have only one or two years of collected calendar; the COVID-19 period (spring 2020 to summer 2021) is not estimated. These are associations after accounting for weather, season and network growth, not a controlled experiment.

---

## Figures

`make figures` writes every chart to `figures/` as a PNG and on six self-contained pages that open in any browser, with hover values and each chart's values as a table.

| Page | What it shows |
|---|---|
| `a_data_overview.html` | which datasets cover which years; Bluebikes trips; the academic calendars; enrollment |
| `b_student_presence.html` | the Student Presence Index; the weekly range of the population and the estimate |
| `c_activity_vs_presence.html` | whether Bluebikes, MBTA and street activity near campuses follows the students |
| `d_map.html` | the campus zones and the Bluebikes and MBTA stations |
| `e_year_explorer.html` | one academic year, week by week: choose a year, move the slider or press Play |
| `f_model_performance.html` | how well the models predict data they were not fitted on, how the final estimate was reached, whether combined models predict better, how far more inputs and models go, what the student calendars add to the best model, whether its intervals hold, the student effect each model implies, what station closures change, whether a missing input explains the largest misses, and whether the years before the pandemic agree |

* **Student Presence Index (0 to 1):** the share of the area's in-person students whose university is in session that week: 1 when every university is in session, 0 when all are on break.
* **The population range:** the upper line takes away only students whose residence halls are closed, the lower line every resident college student not living with their parents whose school is out of session; the estimate from travel records (dark line, with its 95% interval) lies between them. COVID-19 weeks are flagged, and enrollment after fall 2023 and the Census after July 2025 are held at their latest values.

---

## How to Run

You need Python 3.11 or later, `make`, and internet access for the downloads.

```
make install    # create .venv and install the pinned packages in requirements.txt
make all        # make data, make analysis and make figures, in that order
make test       # run the tests
```

| Command | What it does | Time |
|---|---|---|
| `make data` | Downloads every source (about 2 GB on the first run) and writes the processed tables to `data/processed/` | Long on the first run; later runs reuse the downloads |
| `make analysis` | The travel models, the population model and its exploration, the accuracy test, the weekend factor, then the estimate, scenarios and forecast, in that order | About 7 hours on 4 cores: 2 for the model search (`make model-search`), 3 for its checks (`make stack-checks`), ¾ for the student effect the best model implies (`make stack-effects`), ¾ for the closures check (`make closures-check`) and 10 minutes for the check of the remaining misses (`make misses-check`, which downloads snow depth from NOAA and COVID-19 admissions from the CDC) |
| `make figures` | The PNG images and HTML pages in `figures/` | About a minute |
| `make test` | The tests in `tests/`; GitHub Actions runs them on every push | Under a minute |

The processed tables and figures are committed, so `make analysis`, `make figures` and `make test` work on a fresh clone without `make data`. The long steps (the model search, its checks, the effects and the closures check) save each fit to `data/interim/checkpoints/` as it finishes, so a step that is stopped part-way resumes where it stopped when run again, with the same results. Every step can also be run on its own (the Makefile lists them in order, with what each needs). Downloads go to `data/raw/` and intermediate files to `data/interim/`; neither is committed.

---

## Data Sources

| Source | Used for |
|---|---|
| U.S. Census Bureau population estimates (2010–2020 intercensal, latest vintage) | the resident population of each town, each year |
| IPEDS (fall enrollment, distance education, housing capacity) | in-person enrollment of each institution |
| American Community Survey and its microdata, 2020 Census, City of Boston and City of Cambridge student housing reports | how many college students live in the study area, and where |
| Academic calendars of 22 universities, collected by hand; residence hall break policies | the Student Presence Index; which halls close |
| Bluebikes trip files (2015 onward; rider birth year until April 2020) | travel near campuses and in total; riders' ages for the weekend correction |
| MBTA gated station entries (2014 onward) and the 2025 System-Wide Passenger Survey | subway travel; the share of student riders at each station |
| NOAA daily weather at Logan Airport; daily snow depth at Blue Hill Observatory, Milton | weather controls; snow on the ground, tried as an input for the travel models' misses |
| CDC weekly COVID-19 hospital admissions in Massachusetts (NHSN Hospital Respiratory Data) | tried as an input for the travel models' misses |
| City of Boston street counts and 311 service requests | checks; tried as signals |
| MassDOT traffic counts and rideshare trips | not used: not published weekly or monthly for the study area |

The full record of how each source was processed, the decisions taken, and each model and check in detail is in [docs/technical_notes.md](docs/technical_notes.md).

---

## Status

* **Done:** every source processed onto the weekly timeline, the Student Presence Index, the population model and estimate with calibrated intervals and the weekend correction, the travel models, the checks, scenarios and the 2026–27 forecast, the figures and year explorer, tests, and GitHub Actions.
* **Still to do for the final submission:** the final report and the presentation.
