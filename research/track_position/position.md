# Track position: what the data supports

Findings from placing OpenF1 `location` samples on the MultiViewer centerline
([position.py](../../src/f1data/track/position.py)) and timing them against OpenF1 `laps`.
Measured 2026-12-14 on 2024 sessions: Bahrain (quali 9468, race 9472), Spa (9570, 9574),
COTA (9608, 9617). Centerline: `bronze.track__centerline`, method `curvature-v1`.

## Positions are snapped: no driving lines

- **x/y are snapped to a fixed reference path.** On track, 50% of samples sit within
  0.09 m of the centerline, 90% within 0.9 m, 99% within 2.3 m (Bahrain race, all drivers).
  A track is 12-15 m wide and lines differ by metres, so the feed can't show who runs
  wide, uses kerbs or takes a different line. The MultiViewer outline is recorded from
  the same feed, which is why offsets are this small.
- **z is snapped too.** At a given point on the lap, all cars' z agree to within
  0.0-0.1 m (median absolute deviation). It does follow the terrain: Spa spans 102 m.
- **The pit lane is a separate snapped path.** Bahrain's runs at a constant -15.2 m offset.
  Cars teleport onto it (driver 10: 570 m in 0.22 s at pit entry), and positions in it
  can jump backwards ~40 m, so s can cross the same point twice.
- **The feed's frame isn't always the outline's.** Measured 2026-12-20: Suzuka 2023-24
  positions sit ~31 m (shift) off its 2025 outline, Shanghai 2024-25 ~5 m off its 2019 one;
  drivers still agree with each other to 0.1-0.4 m. Off by that much, samples fall outside
  `ON_TRACK_M` (no line passes at all) or onto the wrong leg. `fit_alignment` finds the shift
  and rotation (point-to-line ICP); after it Suzuka sits 0.25-0.34 m off, Shanghai 1.2-1.8 m
  (its outline's shape differs, not only its frame). alignment.py picks and records the
  correction per session. Only positions at racing speed (`racing_samples`) count: in
  qualifying most positions are in the pit lane, which a fit on all of them slides the
  track onto (Bahrain 9468: median 15 m off before filtering, 0.10 m after).
- **Held positions.** Hungary 2026 race (11342): 76% of positions repeat the one before;
  it updates every ~2 s and jumps ~170 m, so runs break on the teleport and gap limits and
  few passes are timed. Not an alignment problem.
- So `offset` tells track from pit lane and nothing more. Driving style has to come from
  along-track signals: braking point, minimum speed and where, throttle pickup, gear,
  time per segment.

## Sampling

- `location` is ~4 Hz (median interval 0.24 s, jittered); `car_data` has its own clock.
  Every driver in a session has the same sample count (Bahrain race: 35,994 each).
- `x = y = 0` means no position (~10% of a race's rows: grid, garage). The matcher skips them.
- Gaps of ~1.1-1.2 s happen right at the timing line (seen at Bahrain). Interpolating
  across them is fine on the straight; a check that refuses gaps over 1 s loses whole laps.
- COTA qualifying has some `z = 0` samples with valid x/y: filter them before using z.

## Matching

- Bahrain race: all 720k samples with a position placed, no lost tracking, ~1 s per
  driver-session (19 s for 20 drivers).
- Unit tests cover a hairpin with legs 16 m apart, a figure-eight crossover, acquiring on
  the crossover by direction, gaps and unplaceable samples.

## Crossing times: methods

`crossing_times` returns all three for every pass, so a model can pick or blend later.

**Notation.** One run of a driver's position samples (no gap over 2 s, on track),
$(t_i, d_i)$ for $i = 0, \dots, N-1$, where $d_i$ is distance along the lap, unwrapped
from $s_i$ and kept non-decreasing:

$$
r_0 = s_0, \qquad r_i = r_{i-1} + \operatorname{wrap}(s_i - s_{i-1}), \qquad d_i = \max_{m \le i} r_m
$$

where $\operatorname{wrap}$ folds a step into $[-L/2, L/2)$. A step back of 30 m or more
starts a new run.

A mark $a$ metres into the lap, on lap $n$, is at $D = nL + a$ ($L$ the lap length).
$k$ is the first index with $d_k \ge D$, so samples $k-1$ and $k$ straddle it.

**linear.** Constant speed between the two samples either side:

$$
t_\text{lin} = t_{k-1} + (t_k - t_{k-1}) \, \frac{D - d_{k-1}}{d_k - d_{k-1}}
$$

**Window.** Both fits use the samples within `FIT_WINDOW_S` = 3 s of $t_\text{lin}$,
about 25 of them, and need at least `MIN_FIT_SAMPLES` = 8 (otherwise NaN):

$$
W = \{\, i : |t_i - t_\text{lin}| \le 3 \,\}
$$

**position_fit.** A quadratic in time, least squares over $W$, with $\tau_i = t_i - t_\text{lin}$:

$$
\min_{c_0, c_1, c_2} \sum_{i \in W} \left( c_0 + c_1 \tau_i + c_2 \tau_i^2 - (d_i - D) \right)^2
$$

The crossing is the real root $\tau^*$ of $c_0 + c_1 \tau + c_2 \tau^2 = 0$ with
$|\tau^*| \le 1$ nearest 0, and $t^* = t_\text{lin} + \tau^*$.

**speed_fit.** `car_data` samples $(u_j, v_j)$, speed in m/s, integrated by the trapezoid rule:

$$
w_0 = 0, \qquad w_j = w_{j-1} + \frac{v_j + v_{j-1}}{2} \, (u_j - u_{j-1})
$$

$w(t)$ interpolates $w_j$ linearly. With $\omega_i = w(t_i)$ and $\bar\omega$ their mean over $W$,
fit a scale $\alpha$ (wheel-speed bias) and a shift $\beta$ (clock offset between the feeds):

$$
\min_{\alpha, \beta} \sum_{i \in W} \left( \alpha (\omega_i - \bar\omega) + \beta - (d_i - D) \right)^2, \qquad \alpha > 0
$$

The crossing is where the fit reaches 0, $w(t^*) = \omega^* = \bar\omega - \beta / \alpha$.
$w$ is piecewise linear, so with $w_j \le \omega^* < w_{j+1}$ inside $[t_\text{lin} - 1, t_\text{lin} + 1]$:

$$
t^* = u_j + (u_{j+1} - u_j) \, \frac{\omega^* - w_j}{w_{j+1} - w_j}
$$

## Timing the line: interpolation results

Lap time from crossings of s = 0, minus OpenF1 `lap_duration`. Excludes lap 1, out-laps
and in-laps (in-laps end on the pit lane's line). Milliseconds, MAE / p95 / max.

| method | Bahrain quali (66 laps) | Bahrain race (668 laps) |
|---|---|---|
| linear | 35 / 105 / 178 | 46 / 120 / 196 |
| PCHIP | 38 / 118 / 183 | 51 / 136 / 209 |
| cubic spline | 42 / 134 / 199 | 54 / 149 / 241 |
| cubic Hermite, `car_data` speed as slope | 35 / 106 / 183 | 48 / 129 / 202 |
| local quadratic least squares, ±3 s | 21 / 59 / 88 | 20 / 50 / 138 |
| **speed fit, ±3 s** | **17 / 60 / 66** | **15 / 41 / 78** |
| speed fit, ±8 s | 17 / 51 / 64 | 13 / 38 / 64 |

- **The samples are noisy, not the interpolation.** Positions scatter 3-5 m (sd) around
  the speed fit, 40-60 ms at straight-line speed. Curves through every sample follow
  that noise, so higher order doesn't help.
- **Speed fit:** integrate `car_data` speed over time (trapezoid), then fit it to the
  positions within ±W s with a scale (wheel-speed bias) and a shift (clock offset between
  feeds) as the only free parameters, and solve for the crossing. Gains flatten past
  ±3 s, at ~15 ms MAE. In qualifying the median drifts with the window (+5 ms at ±3 s,
  +9 ms at ±8 s), so ±3 s.
- **For deltas:** ~15 ms MAE / ~40 ms p95 per crossing, so ~20-55 ms on a two-driver
  delta. Fine for tenths, not thousandths: those need the official sector times (scale
  segments to them once published).
- **`crossing_times` (speed fit, ±3 s), push laps, dry:** MAE 15 ms Bahrain quali, 14 ms
  Bahrain race, 15 ms COTA quali, 19 ms COTA race, 20 ms Spa race.
- **Wet is worse.** Spa 2024 qualifying (rain in 33 of 79 weather readings): push laps
  +32 ms biased, MAE 40 ms, at any window. Wheel speed stops matching ground speed when
  tyres slip, and the slip differs before and after the line. A positions-only quadratic
  does a little better there (MAE 32 ms) but is still worse than dry. Check
  `weather.rainfall` before trusting deltas.
- A Kalman smoother (speed as motion model, positions as measurements) is the principled
  version of the speed fit. Untried; only worth it if ±3 s isn't enough.

## Slope and z: not needed

- The centerline is 2D, while wheel speed measures distance along the sloping road.
  Over a lap the road is only 0.1-0.2% longer (Spa 1.00103, COTA 1.00052).
- Over 250 m sections, wheel distance differs from map distance by ±1.5-2.5%, but slope
  predicts only ±0.4% and correlates −0.05 to 0.30 with what's seen. The rest is likely
  wheel slip, tyre growth and the line being shorter or longer than the centerline in corners.
- Slope-corrected and flat speed fits give the same sector-line timing to within 0.01 m.

## Sector lines

- **OpenF1 has sector times, not where the lines are.** `laps` carries
  `duration_sector_1/2/3`, speed traps, and per-mini-sector status codes
  (`segments_sector_*`), but no mini-sector times.
- **MultiViewer's `miniSectorsIndexes` only covers 11 of 26 circuits.** These are outline
  point indexes of mini-sector ends. Every 2021 layout has them, three 2022 ones do
  (Jeddah, Melbourne, Sakhir), none from 2023 on. Where present, the count matches 2023-24
  laps at 9 of 10 circuits (Jeddah 24 vs 25). The last index is the outline's last point,
  so the outline starts at the timing line.
- **Mini-sector counts drift.** Sector 3 gains mini-sectors in 2025-26 almost everywhere,
  and some sector 1/2 counts change (Monza S1 8→6 in 2024, Hungaroring S2 8→9 and Losail
  S2 7→8 in 2026). A layout recorded once can't follow that.
- **Calibrating from telemetry works.** Take s at (line crossing + `duration_sector_1`)
  and (+ `duration_sector_2`) per lap, with the speed fit, and use the median over laps.
  Qualifying and race agree independently:

  | circuit | S1 line (quali / race) | S2 line (quali / race) | spread per lap |
  |---|---|---|---|
  | Spa | 2238 / 2239 m | 5044 / 5045 m | 30-35 ms |
  | COTA | 1632.6 / 1632.1 m | 3866.7 / 3866.7 m | 24-27 ms |
  | Bahrain | 1760.1 m (quali) | 3932.3 m (quali) | 24-27 ms |

  The spread combines two timing points (line and sector line), so one crossing is
  ~17-25 ms, mid-lap and through corners as well as on the straight.
- **`laps.date_start` vs positions:** the car crosses s = 0 ~0.11 s before `date_start`
  (Bahrain race, IQR −0.16..−0.06 s). Either the line is ~9 m past the outline's start
  or the feeds' clocks differ. Anchoring sectors on our own line crossing avoids it.

## Layouts

- MultiViewer serves one current layout per circuit and ignores the year asked for
  (Suzuka's 2023-24 meetings get its 2025 layout). Within 2023-27, `layout_year` lines up
  with real changes (Catalunya 2023, Melbourne 2022, Singapore 2023, Yas Marina 2021).
- `multiviewer_track_layout_extract` pulls a meeting once, when it first appears, often
  months early. A track changed for a new season keeps the old layout unless re-pulled
  (`meeting_keys` / `refetch_all`). Planned: re-pull meetings within a window around race day.
- **Some outlines differ from the feed's path in shape, not just frame** (2026-12-22). After
  alignment, one 200 m stretch stays 3-10 m off: Shanghai, Miami, Yas Marina, Jeddah, Sakhir 2025-26.
  There 2-26% of positions fall outside `ON_TRACK_M`, so boundaries go untimed (laps with every
  boundary: Shanghai 0%, Miami 16-38%). A centerline built from a race's own positions
  (`track_outline`) puts them 0.04-0.09 m off (worst stretch under 0.25 m) and times every boundary,
  in that season and the next (built from 2024, tested on 2025). Lap times don't change (the line is
  on a straight); sector lines move by a few ms either way.
- **MultiViewer has no layout for Madring** (404, 2026-12-22). `drawn_layout` draws one from the
  2026 race's positions (seed: one clean lap from its date_start) with corners kept by hand in
  `drawn_corners.csv`: numbers from the FIA circuit map, placed by order and direction on the
  outline's curvature. Telemetry puts the sector lines 1805 / 3831 m from the line; the FIA's
  1839 / 3888 m scaled to the outline give 1814 / 3835 m. The race times every boundary.

## Reproducing

Scripts in this folder, run from the repo root with `PYTHONPATH=src`:

```
python research/track_position/fetch_session.py DATA_DIR 2024 1229 9468 9472   # Bahrain quali + race
python research/track_position/match_stats.py DATA_DIR 9472
python research/track_position/crossing_check.py DATA_DIR 9472
python research/track_position/interp_compare.py DATA_DIR 9472 3
python research/track_position/slope_check.py DATA_DIR 9570                       # needs Spa: 2024 1242 9570 9574
```
