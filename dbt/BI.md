# Using these tables in a BI tool

For anyone, or any agent, building reports on where teams gain and lose time and places. Column
definitions are in `models/*/_*.yml`, codes in the `racecraft_codes` seed, and every cut-off named
here is a var in `dbt_project.yml`.

The tables keep the detail and leave the choices to the report: laps are flagged, never removed.

## Tables

All in the BigQuery dataset `silver`.

| Table | One row per | Joins on |
|---|---|---|
| `pace__lap_segments` (fact) | car, lap, corner or straight | `lap_key`, `segment_key`, `session_key`, `entry_key` |
| `racecraft__race_ledger` (fact) | car and place won or lost, races and sprints | `change_id`, `segment_key`, `session_key`, `entry_key` |
| `pace__laps` (dimension, and the fact for speed traps and lap times) | lap | `lap_key`, `session_key`, `entry_key` |
| `pace__segments` (dimension) | corner or straight at a meeting | `segment_key` |
| `season__sessions` (dimension) | session | `session_key` |
| `season__entries` (dimension) | car in a session: driver, team, standings | `entry_key` |
| `racecraft__position_change_context` (detail) | change of place | `change_id` |

Relationships are many to one, from the facts to the dimensions, filtering one way.

- `pace__laps` also carries `session_key` and `entry_key`, so relating it to both the segments fact
  and those dimensions gives two paths. In a tool that objects (Power BI), load it twice: once as a
  dimension of `pace__lap_segments` on `lap_key` alone, once as a fact of its own.
- Don't join the two facts to each other. Put them side by side through the shared dimensions.
- `pace__lap_segments` has millions of rows: query it live or load the seasons needed. It is
  clustered on `session_key`, then `segment_key`, so filtering on them directly is cheapest.

## Measures

| Question | Measure |
|---|---|
| Slower or faster than the field, any grouping | `sum(vs_field_s) / sum(field_time_s)`, positive is slower |
| Seconds a lap | `sum(vs_field_s) / count(distinct if(vs_field_s is not null, lap_key, null))`, only with every segment of the lap in |
| Corner exit, entry, minimum, top speed | `avg(exit_vs_field_kmh)` and likewise `entry_`, `min_`, `max_` |
| Speed trap | `avg(speed_trap_vs_field_kmh)` on `pace__laps` |
| Net places | `sum(places)` on `race_ledger`; won and lost by its sign |

**Two teams against each other:** the difference of their measures. No other baseline is needed.

**Raw speeds and times** (`exit_kmh`, `time_s`) are for one corner at one meeting. Averaged over several,
they mislead as soon as a filter leaves teams with different corners or laps; use the `vs_field` columns.

Don't average per-row percentages; use the ratio of sums.

## Filters

Nothing is applied for you. Without a filter, in-laps, safety car laps and cool-down laps are all in.

| To choose | Column | Table |
|---|---|---|
| Laps fit to compare, ready made | `is_representative` | `laps` |
| The same by hand | `is_clean_lap`, `is_out_lap`, `is_in_lap`, `is_neutralised`, `lap_number`, `ratio_to_fastest` | `laps` |
| Tow or dirty air, per corner or straight | `gap_ahead_s` (any cut-off), or `is_following` (`traffic_gap_s`) | `lap_segments` |
| Traffic over the lap | `share_in_traffic`, null but for dry racing laps | `laps` |
| Wet | `is_wet`, `is_raining`, `compound`; `wet_lap_share` for a session | `laps`, `sessions` |
| Sessions with poor timing data | `timing_grade` | `sessions` |
| Rivals | `team_season_position`, `team_name` | `entries` |
| Corner type | `speed_class`, `class_full_throttle_share` for flat-out kinks | `segments` |

- `is_representative` is each car's best clean lap in qualifying and practice, and the ordinary racing
  laps of a race. Wet laps are in it.
- **Keep qualifying, races and practice apart.** They answer different questions, so put
  `session_type` or `session_name` on every page. A sprint has `session_type` Race: the grand prix is
  `session_name = 'Race'`.
- **Filter tows by segment, not by lap.** A filter on whole laps loses far more data.
- `gap_ahead_s` is null both when no other car was ahead and when the positions can't say;
  `is_following` is null only for the second. So clean air with a cut-off of your own is
  `gap_ahead_s > x or (gap_ahead_s is null and is_following is not null)`, or else `not is_following`.
- `is_neutralised` is for races and sprints. It is null in other sessions, where red flags aren't marked.
  Null is not false: `not is_neutralised` drops them, `is_neutralised is not true` keeps them.
- A tow helps on straights, and following hurts in corners. The gap is as the segment starts.

## What is fixed

The field value behind the `vs_field` columns is worked out before any filter:

- It is the middle value of the cars' representative laps there: on the same lap in a race, so fuel
  cancels; each car's best in other sessions. Tows and wet laps are in it.
- So with tows filtered out, top speeds come out mostly below zero for everyone. Compare teams with
  each other, not with zero.
- It is null where fewer than `field_min_cars` cars have such a lap with that value (`field_cars` counts those with a time). The raw values are
  still there, to build another baseline from.

Also fixed: the class of each corner (`segments` shows the speed and limits it was decided on), and the
standings, which are the season's to date, not as they were at each race.

## Reading the numbers

- **One corner on one lap** is good to about a tenth of a second. Average over laps
  (`README.md`, "How far to trust segment_times").
- **Full throttle** (`full_throttle_share`) reads differently from team to team: compare a car with
  itself, not with others.
- **Minimum and top speeds** are sampled a few times a second, so a short peak can be missed.
- **Speed traps** include any tow; `pace__laps` has only the whole lap's traffic to filter on.
- **A corner across the start line** is two segments with one label.
- **From year to year**, match corners on `circuit_short_name` and `label`, only if the layout is the same.
- **Times** are UTC. `changed_at` in the ledger is usually a few seconds (`feed_lag_s`) after the pass.

## The ledger

- Each change of place is there twice, once per car. Always filter or group by driver or team: over
  everyone, `sum(places)` is zero.
- `reason` and `sub_reason` are facts, and about the car that was passed: a retirement with
  `places = 1` is the other car's. A car passed while pitting is `pit_stop`, whatever the strategy.
- Undercuts, tyre strategy, slow cars and incidents are judgements, kept in
  `position_change_context`. Places lost after an incident are under `on_track` or another reason in the ledger.
- For a classified car the places add up to grid less finish. A car that retired also loses places as
  it stops: `is_classified` tells them apart.
- `segment_key` is null where the pass couldn't be placed. Keep those rows, or totals won't add up.
- The tests `position_changes_replay` and `places_match_feed` list the races whose order is less reliable.

## Examples

Corner exit against the teams outside the top four, no car close ahead:

```sql
select e.team_name, g.speed_class, avg(f.exit_vs_field_kmh) as exit_vs_field_kmh, count(*) as corners
from silver.pace__lap_segments as f
join silver.pace__laps as l on l.lap_key = f.lap_key
join silver.pace__segments as g on g.segment_key = f.segment_key
join silver.season__sessions as s on s.session_key = f.session_key
join silver.season__entries as e on e.entry_key = f.entry_key
where s.year = 2026 and s.session_name = 'Race'
  and l.is_representative and not l.is_wet
  and g.kind = 'corner' and not f.is_following
  and e.team_season_position > 4
group by 1, 2
order by 2, 3 desc
```

Where a team wins and loses places on track:

```sql
select g.label, s.meeting_name, sum(p.places) as net, countif(p.places > 0) as won, countif(p.places < 0) as lost
from silver.racecraft__race_ledger as p
join silver.season__sessions as s on s.session_key = p.session_key
join silver.season__entries as e on e.entry_key = p.entry_key
left join silver.pace__segments as g on g.segment_key = p.segment_key
where s.year = 2026 and s.session_name = 'Race'
  and e.team_name = 'Williams' and p.reason = 'on_track'
group by 1, 2
order by net
```
