-- Who the stewards held at fault, one row per car and incident between cars in a race or sprint,
-- from their decisions (bronze.fia__decisions). Only what they ruled on: a car taken out in an
-- incident they never looked at has no row.
with decisions as (
  select
    d.document,
    d.outcome,
    d.incident_time,
    d.lap,
    d.parties,
    doc.offence,
    s.session_key,
    s.meeting_key,
    s.date_start,
    s.gmt_offset
  from {{ source('fia', 'decisions') }} as d
  join {{ ref('fia_documents') }} as doc using (document)
  -- The title rarely names a race, so the documents' own session_key is mostly null.
  join {{ ref('stg_openf1__sessions') }} as s
    on s.meeting_key = doc.meeting_key and s.session_name = d.session
  where s.session_type = 'Race'
    and d.outcome in ('penalty', 'no_further_action')
    and doc.offence in ('collision', 'driving', 'leaving_track_advantage', 'unsafe_release')
),

-- incident_time is local, to the minute; the session gives the day and the offset.
offsets as (
  select
    *,
    if(starts_with(gmt_offset, '-'), -1, 1)
      * time_diff(parse_time('%H:%M:%S', ltrim(gmt_offset, '+-')), time '00:00:00', second) as offset_s
  from decisions
),

same_day as (
  select
    *,
    timestamp_sub(
      timestamp(datetime(date(timestamp_add(date_start, interval offset_s second)),
        safe.parse_time('%H:%M', incident_time))),
      interval offset_s second
    ) as same_day_at
  from offsets
),

-- One long before the start was after midnight.
timed as (
  select
    * except (gmt_offset, date_start, offset_s, same_day_at),
    if(same_day_at < timestamp_sub(date_start, interval 12 hour),
      timestamp_add(same_day_at, interval 24 hour), same_day_at) as incident_at
  from same_day
),

-- A decision naming one car (a move of its own, no other party) is still an incident for that car.
cars as (
  select
    t.* except (parties),
    p.car_number as driver_number,
    p.role,
    case
      when t.outcome = 'penalty' and p.role = 'subject' then 'own'
      when t.outcome = 'penalty' then 'other'
      else 'none'
    end as fault
  from timed as t
  cross join unnest(t.parties) as p
  -- With no time it can't be matched to a change of place.
  where t.incident_at is not null
    and p.car_number is not null
    and p.role in ('subject', 'other_party')
)

-- An incident often has a decision per car: penalised in either is own fault, and a car another
-- was penalised over stays 'other' though its own decision is no further action.
select
  session_key,
  meeting_key,
  driver_number,
  incident_at,
  max(lap) as lap_number,
  case
    when logical_or(fault = 'own') then 'own'
    when logical_or(fault = 'other') then 'other'
    else 'none'
  end as fault,
  array_agg(distinct offence order by offence) as offences,
  array_agg(distinct document order by document) as documents
from cars
group by session_key, meeting_key, driver_number, incident_at
