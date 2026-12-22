-- The race crofty_lines looks ahead to (its scenario lines): the first round on the calendar
-- not yet run and dated after the last race run, or the round the crofty_if_race var names
-- ("2024/13") to replay a past race as if before it. race_seq is its place after the races run
-- before it. The calendar view has the next season from OpenF1 before Jolpica lists it; empty
-- only when neither has a round left.
with calendar as (
  select c.*, r.race_seq
  from {{ ref('calendar') }} as c
  left join {{ ref('races') }} as r using (season, round)
  where c.race_name != 'Indianapolis 500'
),

target as (
  select *
  from calendar
  {%- if var('crofty_if_race', none) is not none %}
  where format('%d/%d', season, round) = '{{ var("crofty_if_race") }}'
  {%- else %}
  where race_seq is null
    and race_date > (select max(race_date) from {{ ref('races') }})
  qualify row_number() over (order by race_date, round) = 1
  {%- endif %}
)

select
  coalesce(t.race_seq, last_run.race_seq + 1) as race_seq,
  t.season,
  t.round,
  t.race_name,
  t.circuit_id,
  t.circuit_name,
  t.country,
  t.race_date
from target as t
cross join (select max(race_seq) as race_seq from {{ ref('races') }}) as last_run
