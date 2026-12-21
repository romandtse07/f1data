-- Time through each corner and straight per session, driver and lap: its end crossing
-- minus its start crossing, by each of track_crossings' methods. For comparing laps.
with crossings as (
  select
    *,
    lead(linear) over (partition by session_key, driver_number, method, segment order by linear) as next_same
  from {{ ref('track_crossings') }}
),

-- A boundary crossed again within a lap (a spin, a re-crossing) keeps its last entry: the run
-- through the segment starts there. Chosen before its end is looked for, so a missing end
-- leaves the segment out rather than falling back to an earlier run.
entries as (
  select *
  from crossings
  where lap_number is not null
  qualify row_number() over (
    partition by session_key, driver_number, lap_number, method, segment
    order by linear desc
  ) = 1
),

-- A segment ends where the next one starts; the last one at the next lap's segment 1 (s = 0).
segments as (
  select
    meeting_key,
    method,
    segment,
    kind,
    label,
    start_m,
    end_m,
    if(end_m >= lap_length_m, 1, segment + 1) as end_segment
  from {{ source('multiviewer', 'track_segments') }}
  where method = '{{ var('centerline_method') }}'
),

runs as (
  -- The end is the first pass of the end boundary after the start, and no later than the
  -- start boundary's next pass: a missed end pass leaves the segment out, not a lap long.
  -- By time, not lap_number, so the last lap's closing pass counts even outside every lap.
  select
    s.session_key,
    s.meeting_key,
    s.driver_number,
    s.lap_number,
    s.method,
    g.segment,
    g.kind,
    g.label,
    g.start_m,
    g.end_m,
    s.linear as entered_at,
    timestamp_diff(e.linear, s.linear, microsecond) / 1e6 as linear_s,
    timestamp_diff(e.speed_fit, s.speed_fit, microsecond) / 1e6 as speed_fit_s,
    timestamp_diff(e.position_fit, s.position_fit, microsecond) / 1e6 as position_fit_s
  from entries as s
  inner join segments as g
    on g.meeting_key = s.meeting_key
    and g.method = s.method
    and g.segment = s.segment
  inner join crossings as e
    on e.session_key = s.session_key
    and e.driver_number = s.driver_number
    and e.method = s.method
    and e.segment = g.end_segment
    and e.linear > s.linear
    and (s.next_same is null or e.linear <= s.next_same)
  qualify row_number() over (
    partition by s.session_key, s.driver_number, s.method, g.segment, s.linear
    order by e.linear
  ) = 1
)

select * from runs
