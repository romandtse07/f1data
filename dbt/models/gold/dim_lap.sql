-- What a lap was run in, to filter any of the facts by. Nothing is left out: the flags are for the
-- report to use or not. 0 is for a change of place with no lap on record.
select
  {{ lap_id('l.session_key', 'l.driver_number', 'l.lap_number') }} as lap_id,
  l.lap_number,
  l.date_start as lap_start_utc,
  l.stint_number,
  l.compound,
  l.tyre_age,
  st.stint_lap,
  st.stint_length,
  l.track_temperature,
  l.air_temperature,
  l.is_raining,
  l.is_wet,
  l.is_out_lap,
  l.is_in_lap,
  l.is_neutralised,
  l.share_in_traffic,
  t.share_close,
  t.share_behind_lapped_cars,
  l.ratio_to_fastest,
  l.timing_error_s,
  l.is_clean_lap,
  l.is_representative,
  l.is_pace_lap,
  l.is_restart_lap,
  st.is_green,
  d.lap_number is not null as is_time_deleted
from {{ ref('laps') }} as l
join {{ ref('dim_session') }} as s on s.session_id = l.session_key
left join {{ ref('stint_laps') }} as st using (session_key, driver_number, lap_number)
left join {{ ref('traffic') }} as t using (session_key, driver_number, lap_number)
left join (
  select distinct session_key, driver_number, lap_number
  from {{ ref('affected_laps') }}
  where effect = 'time_deleted' and not reinstated
) as d using (session_key, driver_number, lap_number)
union all
select 0, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null,
  null, null, null, null, null, null, null, null
