-- How far to trust each session's crossings and segment times: how often its position feed
-- went quiet while the cars were moving, and how well its laps' segments add up to lap_duration.
-- One row per session with positions and a segmented layout (crossings' scope), timed or not;
-- pending until track_crossings has been through it on today's boundaries. Reports join here to label or leave out sessions.
with positions as (
  select session_key, driver_number, date as sampled_at, x, y
  from {{ source('openf1', 'location') }}
  where not (x = 0 and y = 0)  -- no position
),

-- Each new position: repeats of the last one are the feed holding it, not the car stopping.
new_positions as (
  select *
  from positions
  where true
  qualify not coalesce(
    x = lag(x) over (partition by session_key, driver_number order by sampled_at)
    and y = lag(y) over (partition by session_key, driver_number order by sampled_at),
    false
  )
),

-- The step from the previous new position (a held stretch is one long step), with the
-- chord speeds of the steps either side.
steps as (
  select
    session_key,
    driver_number,
    sampled_at,
    timestamp_diff(sampled_at, lag(sampled_at) over w, millisecond) / 1000 as dt_s,
    sqrt(pow(x - lag(x) over w, 2) + pow(y - lag(y) over w, 2)) / 10 as step_m
  from new_positions
  window w as (partition by session_key, driver_number order by sampled_at)
),

changes as (
  select
    *,
    safe_divide(step_m, dt_s) as mps,
    lag(safe_divide(step_m, dt_s)) over w as prev_mps,
    lead(safe_divide(step_m, dt_s)) over w as next_mps
  from steps
  window w as (partition by session_key, driver_number order by sampled_at)
),

-- Moving time. A short step counts when its chord speed is 10-100 m/s, as in the outline
-- (racing and slow corners; no garage, no stops, no jumps). A long step (a gap) counts when the
-- car was moving either side of it and its chord still shows travel (5 m/s or more: a chord
-- through a hairpin is shorter than the track); a car parked in the garage or stopped under a
-- red flag barely moves, so it doesn't count however long it waits.
feed as (
  select
    session_key,
    sum(dt_s) as moving_s,
    sum(if(dt_s > {{ var('quality_gap_s') }}, dt_s, 0)) / sum(dt_s) as gap_share
  from changes
  where dt_s > 0 and (
    (dt_s <= {{ var('quality_gap_s') }} and mps between 10 and 100)
    or (
      dt_s > {{ var('quality_gap_s') }} and mps between 5 and 100
      and prev_mps between 10 and 100 and next_mps between 10 and 100
    )
  )
  group by session_key
),

-- Sessions track_crossings has been through (it writes an alignment for each), on the boundaries the track has now.
processed as (
  select distinct session_key
  from {{ source('track', 'alignment') }}
  where method = '{{ var("centerline_method") }}'
    and session_key not in (select session_key from {{ ref('session_boundaries') }} where not is_current)
),

-- Every timed lap OpenF1 lists, so laps with no crossings (a hole in the feed) count against the session.
laps as (
  select
    o.session_key,
    o.driver_number,
    o.lap_number,
    t.lap_err_s,
    coalesce(t.is_clean_lap, false) as is_clean_lap
  from {{ ref('stg_openf1__laps') }} as o
  left join (
    select session_key, driver_number, lap_number, any_value(lap_err_s) as lap_err_s, logical_or(is_clean_lap) as is_clean_lap
    from {{ ref('segment_times') }}
    group by session_key, driver_number, lap_number
  ) as t using (session_key, driver_number, lap_number)
  where o.lap_duration is not null
),

timing as (
  select
    session_key,
    count(*) as laps,
    countif(lap_err_s is not null) as checked_laps,
    countif(is_clean_lap) as clean_laps,
    approx_quantiles(abs(lap_err_s), 100)[offset(50)] as median_abs_lap_err_s,
    approx_quantiles(abs(lap_err_s), 100)[offset(90)] as p90_abs_lap_err_s
  from laps
  group by session_key
),

in_scope as (
  select distinct p.session_key, s.meeting_key
  from (select distinct session_key from positions) as p
  inner join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  inner join {{ source('track', 'segments') }} as g
    on g.meeting_key = s.meeting_key and g.method = '{{ var("centerline_method") }}'
),

scored as (
  select
    i.session_key,
    s.meeting_key,
    s.session_name,
    s.date_start,
    coalesce(t.laps, 0) as laps,
    coalesce(t.checked_laps, 0) as checked_laps,
    coalesce(t.clean_laps, 0) as clean_laps,
    safe_divide(t.checked_laps, t.laps) as checked_share,
    safe_divide(t.clean_laps, t.checked_laps) as clean_share,
    t.median_abs_lap_err_s,
    t.p90_abs_lap_err_s,
    f.moving_s,
    f.gap_share,
    p.session_key is not null as is_processed
  from in_scope as i
  left join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  left join timing as t using (session_key)
  left join feed as f using (session_key)
  left join processed as p using (session_key)
)

select
  * except (is_processed),
  case
    when not is_processed then 'pending'
    when gap_share is null or gap_share >= {{ var('quality_unusable_gap_share') }} or checked_laps = 0
      then 'unusable'
    when gap_share >= {{ var('quality_degraded_gap_share') }}
      or checked_share < {{ var('quality_min_checked_share') }}
      or median_abs_lap_err_s > {{ var('clean_lap_max_err_s') }}
      then 'degraded'
    else 'good'
  end as grade
from scored
