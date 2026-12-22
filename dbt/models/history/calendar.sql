{{ config(materialized='view') }}
-- Every championship race on the calendar, run or not: Jolpica's, and for a season Jolpica
-- doesn't list yet, OpenF1's meetings with a race (it publishes the next season sooner). OpenF1
-- rounds are numbered by date, leaving out cancelled and undated meetings; race_date is the
-- meeting's last day (UTC). circuit_id, circuit_name and country are Jolpica's: the circuit of
-- the past race that fell on an OpenF1 meeting with the same circuit_key, or, for a circuit not
-- raced since OpenF1 began, the only circuit raced in that country since 2010; a new venue gets
-- an id from OpenF1's name. source says which.
with jolpica as (
  select season, round, race_name, circuit_id, circuit_name, country, race_date
  from {{ ref('stg_jolpica__races') }}
),

meetings as (
  select *, date(date_end) as end_date
  from {{ ref('stg_openf1__meetings') }}
),

-- OpenF1 circuit_key -> Jolpica circuit_id, from past races on a meeting's last day (+-1).
circuit_keys as (
  select m.circuit_key, any_value(j.circuit_id) as circuit_id
  from meetings as m
  join jolpica as j on j.season = m.year and abs(date_diff(j.race_date, m.end_date, day)) <= 1
  group by 1
),

jolpica_circuits as (
  select circuit_id, circuit_name, country
  from jolpica
  qualify row_number() over (partition by circuit_id order by race_date desc) = 1
),

-- OpenF1 country names -> Jolpica's, from the same matched races (a country not matched keeps
-- its OpenF1 name, mostly the same).
countries as (
  select m.country_name, any_value(j.country) as country
  from meetings as m
  join jolpica as j on j.season = m.year and abs(date_diff(j.race_date, m.end_date, day)) <= 1
  group by 1
),

-- A country's circuit when it's the only one raced there since 2010: an OpenF1 circuit not
-- matched by date is that one (Portimao, Istanbul), else a new venue.
only_circuit_by_country as (
  select country, any_value(circuit_id) as only_circuit_id
  from jolpica
  where season >= 2010
  group by 1
  having count(distinct circuit_id) = 1
),

-- Championship rounds only: meetings with a race (not testing, shakedowns or demos).
race_meetings as (
  select distinct meeting_key
  from {{ ref('stg_openf1__sessions') }}
  where session_type = 'Race' and session_name = 'Race'
),

openf1 as (
  select
    m.year as season,
    cast(row_number() over (partition by m.year order by m.end_date, m.meeting_key) as int64) as round,
    m.meeting_name as race_name,
    -- A new venue gets an id from its OpenF1 name: no circuit history, rather than another's.
    coalesce(
      ck.circuit_id, oc.only_circuit_id,
      regexp_replace(lower(normalize(m.circuit_short_name, NFD)), r'[^a-z0-9]+', '_')
    ) as circuit_id,
    m.circuit_short_name,
    coalesce(c.country, m.country_name) as country,
    m.end_date as race_date
  from meetings as m
  join race_meetings using (meeting_key)
  left join circuit_keys as ck using (circuit_key)
  left join countries as c using (country_name)
  left join only_circuit_by_country as oc on oc.country = coalesce(c.country, m.country_name)
  where m.year not in (select distinct season from jolpica)
    and not m.is_cancelled
    and m.end_date is not null
)

select season, round, race_name, circuit_id, circuit_name, country, race_date, 'jolpica' as source
from jolpica
union all
select
  o.season, o.round, o.race_name, o.circuit_id,
  coalesce(jc.circuit_name, o.circuit_short_name), coalesce(jc.country, o.country), o.race_date, 'openf1'
from openf1 as o
left join jolpica_circuits as jc using (circuit_id)
