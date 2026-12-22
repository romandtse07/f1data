{{ config(materialized='view') }}
-- Every championship race on the calendar, run or not: Jolpica's, and for a season Jolpica
-- doesn't list yet, OpenF1's meetings (it publishes the next season sooner). OpenF1 rounds are
-- numbered by date, leaving out testing and cancelled meetings; race_date is the meeting's last
-- day (UTC). circuit_id, circuit_name and country are Jolpica's: the circuit of the past race
-- that fell on an OpenF1 meeting with the same circuit_key, or, for a circuit not raced since
-- OpenF1 began, of Jolpica's latest race in that country. source says which.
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

latest_by_country as (
  select country, circuit_id
  from jolpica
  qualify row_number() over (partition by country order by race_date desc) = 1
),

openf1 as (
  select
    m.year as season,
    cast(row_number() over (partition by m.year order by m.end_date, m.meeting_key) as int64) as round,
    m.meeting_name as race_name,
    coalesce(ck.circuit_id, lc.circuit_id) as circuit_id,
    m.end_date as race_date
  from meetings as m
  left join circuit_keys as ck using (circuit_key)
  left join countries as c using (country_name)
  left join latest_by_country as lc on lc.country = coalesce(c.country, m.country_name)
  where m.year not in (select distinct season from jolpica)
    and not m.is_cancelled
    and not regexp_contains(lower(m.meeting_name), r'testing')
)

select season, round, race_name, circuit_id, circuit_name, country, race_date, 'jolpica' as source
from jolpica
union all
select o.season, o.round, o.race_name, o.circuit_id, jc.circuit_name, jc.country, o.race_date, 'openf1'
from openf1 as o
left join jolpica_circuits as jc using (circuit_id)
