-- Where each sector starts and ends along a meeting's centerline. OpenF1 has sector times but not where the
-- lines are, so each is where cars were when their official sector time was up: a lap's own pass of s = 0 plus
-- its sector times, placed between the position samples either side, and the median over laps. Each
-- meeting is measured on its own centerline, so meetings are never pooled.
with laps as (
  select
    l.session_key,
    l.driver_number,
    l.lap_number,
    coalesce(l.is_wet, false) as is_wet,
    l.duration_sector_1,
    l.duration_sector_2
  from {{ ref('laps') }} as l
  where l.ratio_to_fastest <= {{ var('push_lap_ratio') }}
    and not l.is_out_lap
),

starts as (
  select c.session_key, c.meeting_key, c.driver_number, c.lap_number, c.speed_fit as line_at
  from {{ ref('track_crossings') }} as c
  join {{ ref('session_boundaries') }} as b on b.session_key = c.session_key and b.is_current
  where c.method = '{{ var('centerline_method') }}'
    and c.at_m = 0
    and c.lap_number is not null
    and c.speed_fit is not null
),

line_times as (
  select
    s.session_key,
    s.meeting_key,
    s.driver_number,
    s.lap_number,
    l.is_wet,
    sector,
    timestamp_add(s.line_at, interval cast(
      if(sector = 1, l.duration_sector_1, l.duration_sector_1 + l.duration_sector_2) * 1e6 as int64
    ) microsecond) as passed_at
  from starts as s
  join laps as l using (session_key, driver_number, lap_number)
  cross join unnest([1, 2]) as sector
  where if(sector = 1, l.duration_sector_1, l.duration_sector_1 + l.duration_sector_2) is not null
),

lap_lengths as (
  select meeting_key, any_value(lap_length_m) as lap_length_m
  from {{ source('track', 'segments') }}
  where method = '{{ var('centerline_method') }}'
  group by 1
),

-- The samples either side of each time, by a sort rather than a range join. Every year of placements is read,
-- on purpose: every meeting has lines to place.
events as (
  select session_key, driver_number, passed_at as event_at, 0 as is_sample, cast(null as float64) as s_m,
    struct(meeting_key, lap_number, sector, is_wet) as line
  from line_times
  union all
  select p.session_key, p.driver_number, p.date, 1, p.s_m, null
  from {{ source('track', 'placements') }} as p
  -- Placed on the centerline the meeting has now, not one since redrawn.
  join lap_lengths as g on g.meeting_key = p.meeting_key and abs(g.lap_length_m - p.lap_length_m) < 0.01
  where p.method = '{{ var('centerline_method') }}'
    and p.s_m is not null
    and p.session_key in (select session_key from line_times)
),

bracketed as (
  select
    *,
    last_value(if(is_sample = 1, struct(event_at, s_m), null) ignore nulls) over (
      partition by session_key, driver_number order by event_at, is_sample
      rows between unbounded preceding and current row
    ) as sample_before,
    first_value(if(is_sample = 1, struct(event_at, s_m), null) ignore nulls) over (
      partition by session_key, driver_number order by event_at, is_sample
      rows between current row and unbounded following
    ) as sample_after
  from events
),

placed as (
  select
    session_key,
    line.meeting_key,
    line.sector,
    line.is_wet,
    sample_before.s_m + (sample_after.s_m - sample_before.s_m) * safe_divide(
      timestamp_diff(event_at, sample_before.event_at, microsecond),
      timestamp_diff(sample_after.event_at, sample_before.event_at, microsecond)
    ) as s_m
  from bracketed
  where is_sample = 0
    and timestamp_diff(sample_after.event_at, sample_before.event_at, microsecond) <= {{ var('quality_gap_s') }} * 1e6
    -- Going back is a spin, or a position that jumped.
    and sample_after.s_m > sample_before.s_m
  -- Wet laps only where a meeting has no dry ones.
  qualify line.is_wet = min(line.is_wet) over (partition by line.meeting_key, line.sector)
),

-- Everything about a line from one list of its laps, so that the placements are read and placed once.
measured as (
  select
    meeting_key,
    sector,
    array_agg(struct(session_key, s_m)) as passes,
    logical_or(is_wet) as is_from_wet_laps
  from placed
  group by 1, 2
),

lines as (
  select
    g.meeting_key,
    g.lap_length_m,
    n as sector,
    (select distinct percentile_cont(p.s_m, 0.5) over () from unnest(m.passes) as p) as line_m,
    (
      select distinct percentile_cont(p.s_m, 0.75) over () - percentile_cont(p.s_m, 0.25) over ()
      from unnest(m.passes) as p
    ) as lap_spread_m,
    (
      select max(median_m) - min(median_m)
      from (
        select distinct p.session_key, percentile_cont(p.s_m, 0.5) over (partition by p.session_key) as median_m
        from unnest(m.passes) as p
      )
    ) as session_spread_m,
    coalesce(array_length(m.passes), 0) as laps,
    (select count(distinct p.session_key) from unnest(m.passes) as p) as sessions,
    m.is_from_wet_laps
  from lap_lengths as g
  cross join unnest([1, 2, 3]) as n
  left join measured as m on m.meeting_key = g.meeting_key and m.sector = n
)

select
  meeting_key,
  '{{ var('centerline_method') }}' as method,
  sector,
  -- The line before's own end, so that no point is in two sectors or between them.
  if(sector = 1, 0, lag(line_m) over (partition by meeting_key order by sector)) as start_m,
  if(sector = 3, lap_length_m, line_m) as end_m,
  lap_length_m,
  laps,
  sessions,
  lap_spread_m,
  session_spread_m,
  is_from_wet_laps
from lines
