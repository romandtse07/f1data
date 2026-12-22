-- OpenF1 race gaps in seconds: interval_s to the car ahead, gap_to_leader_s to the leader. The
-- feed sends strings; a gap counted in laps ("+1 LAP") comes back null, with laps_behind set.
select
  session_key,
  meeting_key,
  driver_number,
  date,
  safe_cast(gap_to_leader as float64) as gap_to_leader_s,
  safe_cast(`interval` as float64) as interval_s,
  cast(regexp_extract(gap_to_leader, r'^\+?(\d+) LAPS?$') as int64) as laps_behind
from {{ source('openf1', 'intervals') }}
