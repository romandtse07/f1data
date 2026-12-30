-- OpenF1 session results: the classification, post-race penalties applied. position is null for a
-- car not classified. number_of_laps is null where OpenF1 gives none, gap_to_leader_s for a lapped car.
select
  session_key,
  meeting_key,
  driver_number,
  safe_cast(json_value(payload, '$.position') as int64) as position,
  safe_cast(json_value(payload, '$.number_of_laps') as int64) as number_of_laps,
  safe_cast(json_value(payload, '$.points') as float64) as points,
  safe_cast(json_value(payload, '$.gap_to_leader') as float64) as gap_to_leader_s,
  coalesce(safe_cast(json_value(payload, '$.dnf') as bool), false) as dnf,
  coalesce(safe_cast(json_value(payload, '$.dns') as bool), false) as dns,
  coalesce(safe_cast(json_value(payload, '$.dsq') as bool), false) as dsq
from {{ source('openf1', 'session_result') }}
