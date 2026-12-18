-- Every race control message about an incident, a penalty or a lap's time, classified, with
-- the cars it names. Read from the message text: OpenF1 leaves driver_number empty on most.
with messages as (
  select
    rc.*,
    farm_fingerprint(format('%d|%t|%s', rc.session_key, rc.date, rc.message)) as message_id,
    upper(trim(rc.message)) as m,
    -- The message without "FIA STEWARDS:" or "CORRECTION:", and "SQ1 - TURN 3" read as "SQ1 TURN 3".
    regexp_replace(
      regexp_replace(upper(trim(rc.message)), r'^(FIA STEWARDS:\s*)?(CORRECTION:*\s*-?\s*)?', ''),
      r'^(S?Q\d)\s*-\s*', r'\1 '
    ) as body
  from {{ ref('stg_openf1__race_control') }} as rc
  where regexp_contains(
    upper(rc.message),
    r'STEWARDS|INCIDENT|PENALTY|REPRIMAND|DISQUALIF|BLACK FLAG|BLACK AND WHITE|BLACK AND ORANGE|DELETED|REINSTATED'
  )
),

parsed as (
  select
    *,
    starts_with(m, 'FIA STEWARDS') as from_stewards,
    regexp_contains(m, r'^(FIA STEWARDS:\s*)?CORRECTION') as is_correction,
    -- The time the incident happened, which ties its messages together: "(14:50:05)" at the end.
    parse_time('%H:%M:%S', regexp_extract(m, r'\((\d{2}:\d{2}:\d{2})\)\s*$')) as incident_time,
    -- A penalty message from the penalty on: no "PENALTY SERVED - ", no "LAP 1 TURN 1 INCIDENT" before it.
    regexp_extract(body,
      r'((?:\d+ SECOND (?:TIME|STOP/GO) |DRIVE[ -]THROUGH |STOP[ /-](?:AND[ -])?GO )PENALTY FOR CARS? .*'
      || r'|^(?:REPRIMAND|WARNING FOR|BLACK FLAG|DISQUALIFI).*)') as penalty_body,
    -- The cars named: "CAR 23 (ALB)", "CARS 1 (VER), 44 (HAM) AND 16 (LEC)", "CAR 246"; or by
    -- acronym alone, "CAR LEC TIME 1:36.518 DELETED".
    regexp_extract(m, r'\bCARS? ((?:\d+(?: \([A-Z0-9]+\))?(?:,\s*|\s+AND\s+)?)+)') as cars_text,
    regexp_extract(body, r'^CAR ([A-Z]{3}) ') as car_acronym_only
  from messages
),

classified as (
  select
    *,
    case
      when starts_with(body, 'PENALTY SERVED') then 'penalty_served'
      when penalty_body is not null then 'penalty'
      when regexp_contains(body, r'\bLAP DELETED\b') then 'lap_deleted'
      when regexp_contains(body, r'\bTIME (?:(?:\d+:)?\d+\.\d+ )?DELETED\b') then 'lap_time_deleted'
      when regexp_contains(body, r'WILL BE REINSTATED') then 'lap_reinstated'
      when starts_with(body, 'BLACK AND WHITE FLAG') then 'black_and_white_flag'
      when starts_with(body, 'BLACK AND ORANGE FLAG') then 'black_and_orange_flag'
      when regexp_contains(body, r'INCIDENT|NOTED|UNDER INVESTIGATION|WILL BE INVESTIGATED|NO FURTHER (INVESTIGATION|ACTION)')
        then 'incident'
      else 'other'
    end as kind,
    case
      when regexp_contains(penalty_body, r'^\d+ SECOND TIME PENALTY') then 'time'
      when regexp_contains(penalty_body, r'^DRIVE[ -]THROUGH PENALTY') then 'drive_through'
      when regexp_contains(penalty_body, r'^(\d+ SECOND )?STOP[ /-](AND[ -])?GO PENALTY') then 'stop_go'
      when starts_with(penalty_body, 'REPRIMAND') then 'reprimand'
      when starts_with(penalty_body, 'WARNING') then 'warning'
      when starts_with(penalty_body, 'BLACK FLAG') then 'black_flag'
      when starts_with(penalty_body, 'DISQUALIFI') then 'disqualified'
    end as penalty_type,
    case
      when regexp_contains(body, r'NO FURTHER ACTION') then 'no_further_action'
      when regexp_contains(body, r'NO FURTHER INVESTIGATION') then 'no_further_investigation'
      when regexp_contains(body, r'WILL BE INVESTIGATED AFTER') then 'investigated_after_session'
      when regexp_contains(body, r'UNDER INVESTIGATION') then 'under_investigation'
      when regexp_contains(body, r'\bNOTED\b') then 'noted'
    end as incident_status
  from parsed
),

-- One row per car named, matched to the session's drivers: by number, or by acronym when
-- that's all the message gives.
named_cars as (
  select
    c.message_id,
    car_index,
    coalesce(cast(regexp_extract(car, r'^\d+') as int64), d_acr.driver_number) as driver_number,
    coalesce(regexp_extract(car, r'\(([A-Z0-9]+)\)'), d_num.name_acronym, c.car_acronym_only) as name_acronym,
    coalesce(d_num.driver_number, d_acr.driver_number) is not null as in_session
  from classified as c
  cross join unnest(
    if(c.cars_text is not null,
      regexp_extract_all(c.cars_text, r'\d+(?: \([A-Z0-9]+\))?'),
      if(c.car_acronym_only is not null, [c.car_acronym_only], []))
  ) as car with offset as car_index
  left join {{ ref('stg_openf1__drivers') }} as d_num
    on d_num.session_key = c.session_key
    and d_num.driver_number = cast(regexp_extract(car, r'^\d+') as int64)
  left join {{ ref('stg_openf1__drivers') }} as d_acr
    on d_acr.session_key = c.session_key
    and regexp_extract(car, r'^\d+') is null
    and d_acr.name_acronym = car
),

cars as (
  select
    message_id,
    array_agg(struct(driver_number, name_acronym, in_session) order by car_index) as cars
  from named_cars
  group by message_id
)

select
  c.message_id,
  c.session_key,
  c.meeting_key,
  c.date,
  c.lap_number as race_lap_number,
  c.category,
  c.flag,
  c.message,
  c.kind,
  if(c.kind = 'incident', c.incident_status, null) as incident_status,
  if(c.kind in ('penalty', 'penalty_served'), c.penalty_type, null) as penalty_type,
  if(c.kind in ('penalty', 'penalty_served'),
    cast(regexp_extract(c.penalty_body, r'^(\d+) SECOND') as int64), null) as penalty_seconds,
  -- What it's for: the text after " - ", or for a lap deletion its cause (TRACK LIMITS, DOUBLE YELLOW).
  nullif(trim(case
    when c.kind in ('lap_deleted', 'lap_time_deleted')
      then regexp_extract(c.body, r'DELETED\s*-\s*(.*?)(?:\s+AT\s+(?:TURN|PIT)|\s+LAP\s+\d|\s*\(|$)')
    when c.kind in ('penalty', 'penalty_served')
      then regexp_replace(regexp_extract(c.penalty_body, r'\s-\s*(.*)$'), r'\s*\(\d{2}:\d{2}:\d{2}\)\s*$', '')
    else regexp_replace(regexp_extract(c.body, r'\s-\s*(.*)$'), r'\s*\(\d{2}:\d{2}:\d{2}\)\s*$', '')
  end), '') as reason,
  -- Where: "TURN 3", "PIT LANE", "PIT EXIT"; for a lap deletion, where the limits were broken.
  nullif(trim(case
    when c.kind in ('lap_deleted', 'lap_time_deleted') then regexp_extract(c.body, r'\bAT ((?:TURN \d+)|(?:PIT \w+))')
    when c.kind in ('incident', 'penalty')
      then regexp_extract(c.body, r'^(?:S?Q\d\s+)?(?:LAP \d+\s+)?(.*?)\s*INCIDENT')
  end), '') as location,
  coalesce(regexp_extract(c.body, r'^(S?Q\d)\b'), regexp_extract(c.body, r'\((S?Q\d)\)\s*$')) as session_part,
  c.incident_time,
  c.from_stewards,
  c.is_correction,
  -- A deleted or reinstated lap: the driver's own lap number when the message gives it ("LAP 2"),
  -- and its time ("TIME 1:30.123").
  if(c.kind in ('lap_deleted', 'lap_time_deleted', 'lap_reinstated'),
    cast(regexp_extract(c.body, r'\bLAP (\d+)\b') as int64), null) as driver_lap_number,
  if(c.kind in ('lap_time_deleted', 'lap_reinstated'),
    coalesce(cast(regexp_extract(c.body, r'\bTIME (\d+):\d+\.\d+') as int64), 0) * 60
      + cast(regexp_extract(c.body, r'\bTIME (?:\d+:)?(\d+\.\d+)') as float64),
    null) as lap_time_s,
  -- "(NEXT LAP)": the offence was at the end of the lap, so the next lap's time goes too.
  c.kind in ('lap_deleted', 'lap_time_deleted') and regexp_contains(c.body, r'\(NEXT LAP') as next_lap_deleted_too,
  -- In order as named; a penalty's car first. Empty for "ALL CARS" (involves_all_cars) or a team.
  coalesce(cars.cars, []) as cars,
  regexp_contains(c.body, r'\bALL CARS\b') as involves_all_cars
from classified as c
left join cars using (message_id)
