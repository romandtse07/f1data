{#
  For the accuracy analyses (analyses/track_position/): every lap whose segments all have a
  `method` time (speed_fit, position_fit or linear), summed and set against OpenF1's
  lap_duration, the only official time to check against. Pit-out laps (timed from pit exit)
  and laps off by max_off_s or more (missing passes, not timing) are left out.
  Columns: session_key, meeting_key, driver_number, lap_number, started_at (its s = 0 pass),
  lap_duration, crossing_s, err_s (crossing_s - lap_duration).
#}
{% macro checked_laps(method='speed_fit', max_off_s=2) %}
  select
    l.session_key,
    l.meeting_key,
    l.driver_number,
    l.lap_number,
    l.started_at,
    o.lap_duration,
    l.crossing_s,
    l.crossing_s - o.lap_duration as err_s
  from (
    select
      session_key,
      meeting_key,
      driver_number,
      lap_number,
      min(if(segment = 1, entered_at, null)) as started_at,
      sum({{ method }}_s) as crossing_s,
      count({{ method }}_s) as timed
    from {{ ref('segment_times') }}
    group by 1, 2, 3, 4
  ) as l
  inner join (
    select meeting_key, count(*) as segments
    from {{ source('multiviewer', 'track_segments') }}
    where method = '{{ var('centerline_method') }}'
    group by 1
  ) as g using (meeting_key)
  inner join {{ ref('stg_openf1__laps') }} as o using (session_key, driver_number, lap_number)
  where l.timed = g.segments
    and o.lap_duration is not null
    and not coalesce(o.is_pit_out_lap, false)
    and abs(l.crossing_s - o.lap_duration) < {{ max_off_s }}
{% endmacro %}
