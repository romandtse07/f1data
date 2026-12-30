-- What a lap was run in, to filter any of the facts by. Nothing is left out: the flags are for the
-- report to use or not. 0 is for a change of place with no lap on record.
select
  {{ lap_id('l.session_key', 'l.driver_number', 'l.lap_number') }} as lap_id,
  l.lap_number,
  l.date_start as lap_start_utc,
  l.stint_number,
  l.compound,
  l.tyre_age,
  l.track_temperature,
  l.air_temperature,
  l.is_raining,
  l.is_wet,
  l.is_out_lap,
  l.is_in_lap,
  l.is_neutralised,
  round(l.share_in_traffic, 3) as share_in_traffic,
  round(l.ratio_to_fastest, 4) as ratio_to_fastest,
  round(l.timing_error_s, 3) as timing_error_s,
  l.is_clean_lap,
  l.is_representative
from {{ ref('laps') }} as l
join {{ ref('dim_session') }} as s on s.session_id = l.session_key
union all
select 0, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null
