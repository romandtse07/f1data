# Building reports in Power BI

For anyone, or any agent, building reports on where teams gain and lose time and places. Import the
`gold` tables. Column definitions are in `models/gold/_gold.yml`, codes in the `racecraft_codes` seed
(`silver.racecraft__racecraft_codes`), and every cut-off named here is a var in `dbt_project.yml`.

The tables keep the detail and leave the choices to the report: laps are flagged, never removed.

## Tables

| Table | One row per |
|---|---|
| `fact_segments` | car, lap, corner or straight: time, speeds, gap ahead |
| `fact_sectors` | car, lap, sector: official time |
| `fact_sector_segments` | corner or straight in a sector at a race: how much of it is there |
| `fact_laps` | lap: time, sectors, speed trap, throttle and brake |
| `fact_place_changes` | place won or lost by a car, races and sprints |
| `fact_pit_visits` | trip through the pit lane by a car, every session |
| `fact_results` | car in a session: points, laps completed, gap to the winner |
| `fact_penalties` | penalty the stewards gave a car, every session |
| `fact_battles` | car in a battle for a place, races and sprints: each battle twice, as chaser and as defender |
| `dim_date` | day, racing or not: race weekend, sessions, breaks |
| `dim_session` | session: race, sprint, qualifying, practice, testing |
| `dim_entry` | car in a session: driver, team, standings, grid, finish |
| `dim_segment` | corner or straight at a race, with what its class was decided on |
| `dim_sector` | sector at a race: where it is, how long |
| `dim_lap` | lap: tyre, stint, weather, traffic, flags |
| `dim_track_point` | point of a race's track, for a map |

Every season and every session with laps or pit visits is in them. Leave out what you don't want, on import or in the report.

## Setting up the model

1. Get data, Google BigQuery, dataset `gold`, all its tables, **Import**.
2. Relationships, all one to many from the dimension, cross-filter direction **single**:

| From | To |
|---|---|
| `dim_date[date]` | `session_date` in every `fact_` table |
| `dim_session[session_id]` | every `fact_` table with it |
| `dim_entry[entry_id]` | every `fact_` table |
| `dim_lap[lap_id]` | every `fact_` table but `fact_results` |
| `dim_segment[segment_id]` | `fact_segments`, `fact_place_changes`, `fact_sector_segments`, `dim_track_point` |
| `dim_sector[sector_id]` | `fact_sectors`, `fact_sector_segments`, `dim_track_point` |

- **To import less**, filter in Power Query, before loading, and BigQuery does the work: filter `dim_session` by
  `year` and `session_type`, then merge each fact with it on `session_id` (inner join) and remove the merged
  column. For seasons alone, a date filter on each fact's `session_date` is enough. Practice is the largest
  part of `fact_segments`. The dimensions can stay whole.
- **For a smaller file**, round in Power Query, before loading (Transform, Rounding): Power BI stores repeated
  values far smaller. The columns of `fact_segments` matter most. Nothing is rounded for you, so set the
  decimals shown with each column's format.
- Power BI guesses `dim_lap` to `fact_laps` and `dim_entry` to `fact_results` are one to one, both ways. Change them to one to many, single.
- Don't relate the dimensions to each other or the facts to each other: that gives two paths. `dim_segment` and
  `dim_sector` to `dim_track_point` are the exceptions.
- `fact_sector_segments` is about the track, not a session: it joins `dim_sector` and `dim_segment` only.
- Hide the `_id` columns and set them to not summarise. Turn off auto date/time.
- Mark `dim_date` as the date table, on `date`. Sort `month_name` by `month` and `weekday` by `weekday_number`.
- `dim_session[race_label]` sorts by itself. For corners in track order, pick one race, add `segment_order` to
  the visual and sort on that. "Sort by column" is refused: a name has another order at another track.

## Measures

```dax
% vs field = DIVIDE ( SUM ( fact_segments[vs_field_s] ), SUM ( fact_segments[field_time_s] ) )

Seconds a lap vs field =
DIVIDE (
    SUM ( fact_segments[vs_field_s] ),
    CALCULATE ( DISTINCTCOUNT ( fact_segments[lap_id] ), NOT ISBLANK ( fact_segments[vs_field_s] ) )
)

-- What a sector is like: by dim_sector[sector], and dim_segment[speed_class] for slow, medium and fast. One race at a time.
Sector metres = SUM ( fact_sector_segments[length_m] )

Sector corners = CALCULATE ( DISTINCTCOUNT ( fact_sector_segments[segment_id] ), KEEPFILTERS ( dim_segment[kind] = "corner" ) )

Corners cut by a sector line = CALCULATE ( [Sector corners], KEEPFILTERS ( fact_sector_segments[is_cut] = TRUE () ) )

Corner exit vs field = CALCULATE ( AVERAGE ( fact_segments[exit_vs_field_kmh] ), KEEPFILTERS ( dim_segment[kind] = "corner" ) )

Top speed vs field = CALCULATE ( AVERAGE ( fact_segments[max_vs_field_kmh] ), KEEPFILTERS ( dim_segment[kind] IN { "straight", "kink" } ) )

Speed trap vs field = AVERAGE ( fact_laps[speed_trap_vs_field_kmh] )

Net places = SUM ( fact_place_changes[places] )

Places won = CALCULATE ( COUNTROWS ( fact_place_changes ), KEEPFILTERS ( fact_place_changes[places] = 1 ) )

Places lost = CALCULATE ( COUNTROWS ( fact_place_changes ), KEEPFILTERS ( fact_place_changes[places] = -1 ) )

Laps = DISTINCTCOUNT ( fact_segments[lap_id] )
```

Positive is slower for times, faster for speeds.

**Against another team**, picked by the reader: add a table related to nothing, and a measure.

```dax
Compare with = DISTINCT ( dim_entry[team] )

% vs other team =
VAR other = SELECTEDVALUE ( 'Compare with'[team] )
VAR ours = [% vs field]
VAR theirs = CALCULATE ( [% vs field], REMOVEFILTERS ( dim_entry ), dim_entry[team] = other )
RETURN
    IF ( NOT ISBLANK ( other ) && NOT ISBLANK ( ours ) && NOT ISBLANK ( theirs ), ours - theirs )
```

The difference of the two teams' figures is their gap, for any `vs field` measure. Blank until one team
is picked, and where either has no data: DAX would subtract a blank as 0.

- `Seconds a lap vs field` is for whole laps, or for a kind of corner as its part of the lap. Once segments
  are filtered by `is_following` or `gap_ahead_s`, a lap with a few left still counts as one and the figure
  comes out too small: use `% vs field` there.
- `vs field` percentages are ratios of sums: don't average them.
- Raw speeds and times (`exit_kmh`, `time_s`) are for one corner at one race. Averaged over several, they
  mislead once a filter leaves teams with different corners or laps: use the `vs_field` columns.

## Filters

**Lap filters cut places too.** `dim_lap` also filters `fact_place_changes`, and `is_representative` and `is_pace_lap` leave out
lap 1, stops and safety cars, where many places change hands. Put it on the pace visuals (a visual-level
filter), not on the page or in a slicer that reaches the places visuals.

Nothing is applied for you. Without a filter, in-laps, safety car laps and cool-down laps are all in.

| To choose | Column |
|---|---|
| Laps fit to compare, for corners and straights | `dim_lap[is_representative]` |
| Laps fit to compare, for lap times, sectors and speed traps | `dim_lap[is_pace_lap]` |
| The same by hand | `dim_lap`: `is_clean_lap`, `is_out_lap`, `is_in_lap`, `is_neutralised`, `is_restart_lap`, `lap_number`, `ratio_to_fastest` |
| Tow or dirty air, per corner or straight | `fact_segments[gap_ahead_s]` (any cut-off), or `is_following` (`traffic_gap_s`) |
| Traffic over the lap | `dim_lap[share_in_traffic]`; high behind a safety car, so add `is_neutralised` |
| Tyre wear over a stint | `dim_lap[is_green]`, with `stint_lap` or `tyre_age` on the axis |
| Wet | `dim_lap[is_wet]`, `is_raining`, `compound`; `dim_session[wet_lap_share]` |
| Sessions with poor timing data | `dim_session[timing_grade]`; in an unusable one, `time_s` can be seconds or more out on laps that aren't `is_representative` |
| Races with a less reliable running order | `dim_session[is_order_doubtful]` |
| Rivals | `dim_entry[team_season_position]`, `team` |
| Corner type | `dim_segment[speed_class]`; `class_full_throttle_share` for corners taken flat. Bends with no number are `kink` |

- `is_representative` is each car's best clean lap in qualifying and practice, and the ordinary racing laps of a
  race. Wet laps are in it.
- `is_pace_lap` is the same without "clean", which says only that the lap's segments could be timed. Where a race's
  positions failed, `is_representative` has next to none of its laps, and their lap times are still good. It leaves out the first lap after
  a red flag too (`is_restart_lap`).
- Both can pick a lap whose time the stewards deleted: a car's best here isn't always its official one. `is_time_deleted` has those laps.
- **Keep races, qualifying and practice apart**: put `session_name` on every page. A sprint's `session_type` is
  Race too; the grand prix is `session_name` Race.
- **What practice and testing have:** laps, segments, speeds, tyres and gaps ahead. `fact_place_changes`, grid
  places and points are for races and sprints only: a car going by another in practice or qualifying is not an overtake.
  Fuel loads and programmes in practice aren't known, so its `vs field` figures say little about pace.
- **Filter tows by segment, not by lap.** A filter on whole laps loses far more data.
- A tow helps on straights, and following hurts in corners. The gap is as the segment starts.

**Blanks.** DAX counts a blank as 0 and as FALSE, so these go wrong without an error:

- `gap_ahead_s < 1` also takes the blanks, where nobody was ahead. Add `NOT ISBLANK ( ... )`.
- `is_following = FALSE ()` also takes the rows where the positions can't say. Use `== FALSE ()`.
- `is_neutralised` and `is_green` are blank for the few laps with no start time or no stint. A slicer on False
  keeps only the known ones.
- `gap_ahead_s` is blank both with nobody ahead and where the positions can't say. `is_following` is
  blank only for the second.

## Drill-through

From a team's figure down to laps that can be checked against a replay:

1. **Team page**: `% vs field` by `speed_class`, net places by `reason`; slicers for year and
   session, and `is_representative` as a filter on the pace visuals only.
2. **Race page**: the same by `race_label` and `segment`.
3. **Laps page**, drill-through on `team`, `race_label`, `session_name` and `segment`: a table of `driver`,
   `lap_number`, `compound`, `tyre_age`, `time_s`, `field_time_s`, `vs_field_s`, `exit_kmh`, `gap_ahead_s`,
   `lap_start_utc` and `seconds_into_lap`. The replay time is the last two added up.
4. **Places page**, drill-through on `team`, `race_label` and `reason`: `changed_at_utc`, `lap_number`,
   `driver`, `other_driver`, `places`, `sub_reason`, `context`, `segment`.

Keep all filters on, so a detail page shows the rows behind the number that was clicked.

## Track map

`dim_track_point` has every race's track. To draw one circuit, coloured by a measure (Deneb):

1. Single-select slicers on `dim_segment[circuit]` and `dim_segment[layout_year]`: a circuit with two layouts would
   otherwise draw both.
2. A filter on the visual, `dim_track_point[is_layout_shape]` True: one race's outline, not every race's on that
   layout. The colours still come from all the races the page's filters leave. To draw a certain race's own
   outline, filter `dim_track_point[race_label]` instead; a race picked in `dim_session` doesn't reach this table.
3. Fields, not summarised: `dim_segment[segment_order]`, `dim_track_point[point_order]`, `x_m`, `y_m`; and a measure:

```dax
Map % vs field = IF ( NOT ISEMPTY ( dim_track_point ), [% vs field] )

Map % vs field by speed class =
VAR class = CALCULATE ( SELECTEDVALUE ( dim_segment[speed_class] ), dim_track_point )
RETURN
    IF (
        NOT ISEMPTY ( dim_track_point ),
        CALCULATE ( [% vs field], REMOVEFILTERS ( dim_segment[segment_order] ), dim_segment[speed_class] = class )
    )
```

- Without the `ISEMPTY` check every point comes back once for every segment. For turns against straights, use `kind`
  in place of `speed_class`; kinks are a kind of their own. The class is the drawn race's: a corner can be in another class in another season.
- **By sector**, use `dim_sector[sector]` and a measure over `fact_sectors[time_s]`. It has no field value: the report
  works out what to compare with. A sector line can cut a corner in two: draw a line per `segment_order` and sector.
- Draw a line per `segment_order`, ordered by `point_order`. Not per `segment`, `kind` or `speed_class`: those are in
  several places round the lap, and one line would cut across the map.
- **Gaps:** a point is in one segment only, so each line stops a point short of the next one, and the last a point short of
  the start line. At a metre or so it doesn't show. If it does, or after thinning, draw the whole lap first in
  a neutral colour, as one closed line (`linear-closed`), with the segments over it.
- Give x and y the same scale, metres to pixels, or the track is stretched.
- **To thin**, filter `dim_track_point[thinning_step]`: at least 8 keeps every eighth point, and so on by powers of 2.
  Too high and the shortest segments are left without a point. For less to import, keep only `is_layout_shape`.
- **Part of the lap missing:** the visual's row limit, or corners with no figure under the page's filters. To draw those
  too, add a measure `COUNTROWS ( dim_track_point )` to the visual.

## What is fixed

The field value behind the `vs_field` columns is worked out before any filter:

- It is the middle value of the cars' representative laps there: on the same lap in a race, so fuel
  cancels; each car's best in qualifying and practice. Tows and wet laps are in it.
- So with tows filtered out, top speeds come out mostly below zero for everyone. Compare teams with
  each other, not with zero.
- It is blank where fewer than `field_min_cars` cars have such a lap with that value (`field_cars`
  counts those with a time). The raw values are still there.
- The speed trap's (`speed_trap_vs_field_kmh`) is the middle value of the whole session's pace laps (`is_pace_lap`) instead.

Also fixed: the class of each corner (`dim_segment` shows the speed and limits it was decided on), and the
standings, which are the season's to date, not as they were at each race.

## Reading the numbers

- **One corner on one lap** is good to about a tenth of a second. Average over laps
  (`README.md`, "How far to trust segment_times").
- **Full throttle** (`full_throttle_share`, per lap and per segment) reads differently from team to team: compare a car with
  itself, not with others.
- **Minimum and top speeds** are sampled a few times a second, so a short peak can be missed.
- **Speed traps** include any tow; only the whole lap's traffic is there to filter on.
- **A corner across the start line** is two segments with one name.
- **Kinks** (`K4`) are bends nobody numbered, kept out of the straights either side. `Top speed vs field` counts them
  with the straights; `Corner exit vs field` leaves them out.
- **From year to year**, match corners on `circuit`, `layout_year` and `segment` (all in `dim_segment`).
- **Times** are UTC. `changed_at_utc` is usually a few seconds (`feed_lag_s`) after the pass.

## Places won and lost

- Each change of place is there twice, once per car, so over everyone `Net places` is zero. Always
  filter or group by driver or team.
- `reason` and `sub_reason` are facts, and about the car that was passed: a retirement with
  `places` 1 is the other car's. A car passed while pitting is `pit_stop`, whatever the strategy,
  and so is a place gained from inside the pit lane (`from_pit_lane`).
- `on_track` includes lap 1. Put `sub_reason` beside `reason`, or exclude `lap_1`, to tell the start from
  passes later on.
- `context` (undercut, overcut, slow car, other strategy) and `passed_incident_fault` are judgements, by
  our own cut-offs. They too are about the change as a whole, or the car passed.
- **Safety car timing:** `passing_stop_under` and `passed_stop_under` say what each car's stop was made
  under. The passing car gained from it where its own is `safety_car`, `vsc` or `red_flag` and the
  other's is `green`; blank means it never stopped again. Leave out `context` `pit_cycle`, places that went
  back at the next stop. `is_neutralised` is about the moment the place changed, often before the safety car. Both name the car that passed or was passed,
  whichever row it is: with `places` -1, this car is the passed one.
- `stop_laps_apart` is how far apart the two stops were. `context` calls any later stop that kept the place an
  overcut, so filter on this for close ones.
- Places lost after an incident are under `on_track` or another reason; `passed_incident_fault` finds them.
- For a classified car the places add up to grid less finish. A car that retired also loses places as
  it stops: `dim_entry[is_classified]` tells them apart.
- A change that couldn't be placed is at the `Unknown` segment. Keep those, or totals won't add up.
- **Doubtful data:** `dim_session[is_order_doubtful]` marks the few races whose running order is less reliable,
  by `wrong_place_share` and `wrong_order_share`. `fact_place_changes[is_doubtful]` marks cars that pass many
  others in one instant. Label them rather than filter them out: without them places don't add up.

## Pit visits and battles

- Outside races `lane_duration_s` is mostly time in the garage: keep `session_type` Race for pit stop times.
  `loss_s` is what a stop cost; compare those with `made_under` green.
- `is_estimated` visits have no measured times. A drive-through or stop-go is `is_penalty`, not a stop.
- A battle is in `fact_battles` once for each car. Filter `role`, or count `battle_id` distinct: a team's
  battles as chaser that ended in `passed` are passes made, as defender places lost.
- A filter on `dim_lap` goes by the lap a battle began on or the lap the car came in on. Leave
  `is_representative` off these visuals: no in-lap is.

## A season in review

- **Laps led:** rows of `fact_laps` with `position` 1. OpenF1 lacks some laps, most of all Miami 2025's first half. A race as a chart: `position` or `gap_to_leader_s` by `dim_lap[lap_number]`, a line per driver.
- **The championship as it went:** `Points so far` below by `dim_session[round]`, one `year` picked. Not `dim_entry[points]`: no filter on
  `dim_session` reaches `dim_entry`. `driver_season_position` and `team_season_position` are
  where it stands now, the same on every row.
- **Retirements:** count rows of `fact_results` with `dim_entry[is_dnf]` True, by `dim_entry[retirement_category]` (grands prix only).
- **Penalties:** filter `fact_penalties[penalty_type]`; a decision with a time penalty and licence points is two rows. Leave out
  `is_suspended` for those that counted.

```dax
Points so far =
VAR this_round = MAX ( dim_session[round] )
RETURN
    CALCULATE (
        SUM ( fact_results[points] ),
        FILTER ( ALL ( dim_session[round], dim_session[race], dim_session[race_label] ), dim_session[round] <= this_round )
    )
```

## More detail, in silver

Gold is made from `silver.pace__lap_segments`, `pace__laps`, `pace__segments`, `season__sessions`,
`season__entries`, `racecraft__race_ledger`, `racecraft__position_change_context`, `racecraft__battles`,
`racecraft__traffic`, `racecraft__lap_positions`, `race_control__penalties`, `history__retirements`, `strategy__stint_laps`, `strategy__lap_telemetry`, `strategy__pit_visits`, `strategy__pit_loss` and `stg_openf1__session_result`: the
same rows and values, with text keys. A gold id reads back to silver: `session_id` is `session_key`; `lap_id` is the session,
the car in two digits and the lap in three; `change_id` is the same in both.

A check in SQL, corner exit against the teams outside the top four with no car close ahead:

```sql
select e.team, g.speed_class, avg(f.exit_vs_field_kmh) as exit_vs_field_kmh, count(*) as corners
from gold.fact_segments as f
join gold.dim_lap as l using (lap_id)
join gold.dim_segment as g using (segment_id)
join gold.dim_session as s using (session_id)
join gold.dim_entry as e using (entry_id)
where s.year = 2026 and s.session_name = 'Race'
  and l.is_representative and not l.is_wet
  and g.kind = 'corner' and not f.is_following
  and e.team_season_position > 4
group by 1, 2
order by 2, 3 desc
```
