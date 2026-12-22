-- Each constructor's tier (front, mid, back) before each race run and before next_race.
-- Pace at a race is a gap to the fastest team, in percent: in qualifying (Jolpica: the team's
-- best time of Q1-Q3; none for the race when the sessions' fastest times show the conditions
-- changed) and in the race (OpenF1, from 2023: each lap against the field's median on the same
-- lap and compound, so fuel and tyre type cancel; the team's median of that against the best
-- team's), their mean, either alone when the other is missing. The tier is from that
-- gap over earlier races this season (last season's for round 1), weighted
-- scenario_odds_decay ** races-ago, sorted and cut at the biggest jump between neighbours in
-- the faster half (never between the two fastest) and in the slower half. Races without a qualifying time for every team
-- (before 1994, most of 1996-2002) count by mean grid slot instead, for every team of that
-- race (measure says which). A row of the team_tier_overrides seed (from its round on, that
-- season) replaces the cut: tiers are colloquial. A team's first race gets no row.
{%- set decay = var('scenario_odds_decay') %}
with pace_entries as (
  select distinct race_seq, season, round, constructor_id
  from {{ ref('driver_race') }}
),

-- Qualifying sessions whose fastest times differ by more than quali_conditions_max_pct: the
-- conditions changed (wet and dry), so times from different sessions don't compare. Q3 ran on
-- race fuel in 2006-2009, slower by design: left out of the check then (best_s takes Q2 anyway).
pace_quali_changed as (
  select race_seq
  from (
    select
      r.race_seq,
      min(q.q1_s) as q1,
      min(q.q2_s) as q2,
      min(if(r.season between 2006 and 2009, null, q.q3_s)) as q3
    from {{ ref('stg_jolpica__qualifying') }} as q
    join {{ ref('races') }} as r using (season, round)
    where coalesce(q.q1_s, q.q2_s, q.q3_s) > 0
    group by 1
  )
  where 100 * (
    (select max(t) from unnest([q1, q2, q3]) as t where t > 0)
    / (select min(t) from unnest([q1, q2, q3]) as t where t > 0) - 1
  ) > {{ var('quali_conditions_max_pct') }}
),

pace_quali_best as (
  select
    r.race_seq,
    q.constructor_id,
    min((select min(t) from unnest([q.q1_s, q.q2_s, q.q3_s]) as t where t > 0)) as best_s
  from {{ ref('stg_jolpica__qualifying') }} as q
  join {{ ref('races') }} as r using (season, round)
  group by 1, 2
),

pace_quali as (
  select race_seq, constructor_id, 100 * (best_s / min(best_s) over (partition by race_seq) - 1) as gap_pct
  from pace_quali_best
  where best_s is not null
    and race_seq not in (select race_seq from pace_quali_changed)
),

-- OpenF1 race sessions matched to races run by date (a night race's UTC date can be a day on).
pace_race_sessions as (
  select s.session_key, r.race_seq, r.season, r.round
  from {{ ref('stg_openf1__sessions') }} as s
  join {{ ref('races') }} as r
    on r.season = extract(year from s.date_start)
    and abs(date_diff(date(s.date_start), r.race_date, day)) <= 1
  where s.session_name = 'Race'
),

pace_car_teams as (
  select distinct season, round, car_number, constructor_id
  from {{ ref('stg_jolpica__results') }}
  where car_number is not null
),

pace_race_laps as (
  select rs.race_seq, ct.constructor_id, l.session_key, l.lap_number, l.lap_duration, st.compound
  from pace_race_sessions as rs
  join {{ ref('stg_openf1__laps') }} as l using (session_key)
  join {{ ref('stg_openf1__stints') }} as st
    on st.session_key = l.session_key and st.driver_number = l.driver_number
    and l.lap_number between st.lap_start and st.lap_end
  join pace_car_teams as ct
    on ct.season = rs.season and ct.round = rs.round and ct.car_number = l.driver_number
  -- Not lap 1, out-laps or in-laps (a stint's last lap).
  where l.lap_duration > 0
    and l.lap_number > 1
    and not coalesce(l.is_pit_out_lap, false)
    and l.lap_number < st.lap_end
  -- Not behind a safety car or stuck in a queue.
  qualify l.lap_duration < 1.07 * min(l.lap_duration) over (partition by l.session_key)
),

pace_lap_residuals as (
  select
    *,
    100 * (lap_duration / percentile_cont(lap_duration, 0.5) over same_lap - 1) as res_pct,
    count(*) over same_lap as cars
  from pace_race_laps
  window same_lap as (partition by session_key, lap_number, compound)
),

pace_race_team as (
  select race_seq, constructor_id, approx_quantiles(res_pct, 2)[offset(1)] as med_pct
  from pace_lap_residuals
  where cars >= 5
  group by 1, 2
),

pace_race as (
  select race_seq, constructor_id, med_pct - min(med_pct) over (partition by race_seq) as gap_pct
  from pace_race_team
),

-- Each team's pace at each race run, as above; quali_complete: every team has a qualifying time.
team_pace as (
  select
    e.race_seq,
    e.season,
    e.round,
    e.constructor_id,
    q.gap_pct as quali_gap_pct,
    ra.gap_pct as race_gap_pct,
    logical_and(q.gap_pct is not null) over (partition by e.race_seq) as quali_complete
  from pace_entries as e
  left join pace_quali as q using (race_seq, constructor_id)
  left join pace_race as ra using (race_seq, constructor_id)
),

targets as (
  select distinct race_seq, season, round, constructor_id from {{ ref('driver_race') }}
  union distinct
  select distinct race_seq, season, round, constructor_id from {{ ref('driver_race_scenarios') }}
),

grid as (
  select race_seq, constructor_id, avg(grid_effective) as grid
  from {{ ref('driver_race') }}
  group by 1, 2
),

-- Each target team's earlier races this season.
history as (
  select
    t.race_seq,
    t.constructor_id,
    pow({{ decay }}, t.race_seq - p.race_seq) as w,
    -- A race's qualifying gaps only when every team has one; race-lap gaps either way.
    (coalesce(if(p.quali_complete, p.quali_gap_pct, null), 0) + coalesce(p.race_gap_pct, 0))
      / nullif(if(p.quali_complete and p.quali_gap_pct is not null, 1, 0) + if(p.race_gap_pct is null, 0, 1), 0)
      as gap_pct,
    g.grid
  from targets as t
  join team_pace as p
    on p.constructor_id = t.constructor_id
    and p.race_seq < t.race_seq
    -- A car's pace is its season's: the first round goes by last season.
    and p.season = if(t.round = 1, t.season - 1, t.season)
  join grid as g on g.race_seq = p.race_seq and g.constructor_id = p.constructor_id
),

measured as (
  select
    t.race_seq,
    t.season,
    t.round,
    t.constructor_id,
    sum(h.w * h.gap_pct) / nullif(sum(if(h.gap_pct is null, 0, h.w)), 0) as gap_pct,
    sum(h.w * h.grid) / nullif(sum(if(h.grid is null, 0, h.w)), 0) as grid
  from targets as t
  left join history as h using (race_seq, constructor_id)
  group by 1, 2, 3, 4
),

-- Pace when every team of the race with a past has some, else grid slot for all of them. A
-- team's first race has neither: no tier.
chosen as (
  select
    *,
    if(logical_and(gap_pct is not null or grid is null) over (partition by race_seq), 'pace', 'grid') as measure
  from measured
),

ordered as (
  select
    *,
    if(measure = 'pace', gap_pct, grid) as value
  from chosen
  where if(measure = 'pace', gap_pct, grid) is not null
),

-- jump: the gap to the team ahead; faster_half: the team ahead is in the faster half.
jumps as (
  select
    *,
    value - lag(value) over by_value as jump,
    row_number() over by_value as rn,
    row_number() over by_value - 1 <= ceil(count(*) over (partition by race_seq) / 2) as faster_half
  from ordered
  window by_value as (partition by race_seq order by value, constructor_id)
),

-- The front cut is the biggest jump in the faster half, the back cut the biggest in the slower
-- (two biggest overall can both sit at one end). Never between the two fastest: at least two
-- frontrunners, and a dominant team's margin doesn't decide who else is one (the third goes by
-- its gap to the second).
cuts as (
  select
    *,
    jump is not null
      and rn > 2
      and row_number() over (
        partition by race_seq, faster_half order by if(rn > 2, jump, null) desc nulls last, constructor_id
      ) = 1
      as is_cut
  from jumps
),

auto as (
  select
    *,
    1 + countif(is_cut) over (
      partition by race_seq order by value, constructor_id rows between unbounded preceding and current row
    ) as tier_n
  from cuts
),

overrides as (
  select a.race_seq, a.constructor_id, o.tier
  from auto as a
  join {{ ref('team_tier_overrides') }} as o
    on o.season = a.season and o.constructor_id = a.constructor_id and o.from_round <= a.round
  qualify row_number() over (partition by a.race_seq, a.constructor_id order by o.from_round desc) = 1
)

select
  a.race_seq,
  a.season,
  a.round,
  a.constructor_id,
  a.measure,
  a.gap_pct,
  a.grid,
  ['front', 'mid', 'back'][offset(a.tier_n - 1)] as auto_tier,
  coalesce(o.tier, ['front', 'mid', 'back'][offset(a.tier_n - 1)]) as tier,
  o.tier is not null as is_override
from auto as a
left join overrides as o using (race_seq, constructor_id)
