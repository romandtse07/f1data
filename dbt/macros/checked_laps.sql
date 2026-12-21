{#
  For the accuracy analyses (analyses/track_position/): every lap whose segments all have a
  `method` time (speed_fit, position_fit or linear), summed and set against its lap_duration,
  the only official time to check against. A lap is complete where segment_times has a
  lap_err_s (every segment there, all timed by speed_fit), so every method is checked on the
  same laps; laps off by max_off_s or more (missing passes, not timing) are left out.
  Columns: session_key, meeting_key, driver_number, lap_number, started_at (its s = 0 pass),
  lap_duration, crossing_s, err_s (crossing_s - lap_duration).
#}
{% macro checked_laps(method='speed_fit', max_off_s=2) %}
  select
    *,
    crossing_s - lap_duration as err_s
  from (
    select
      session_key,
      meeting_key,
      driver_number,
      lap_number,
      min(if(segment = 1, entered_at, null)) as started_at,
      any_value(lap_duration) as lap_duration,
      sum({{ method }}_s) as crossing_s
    from {{ ref('segment_times') }}
    where lap_err_s is not null
    group by 1, 2, 3, 4
    having count({{ method }}_s) = count(*)
  )
  where abs(crossing_s - lap_duration) < {{ max_off_s }}
{% endmacro %}
