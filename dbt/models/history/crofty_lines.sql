-- Every fact in stat_facts read out as a line, against the last time it happened.
-- A metric with since = record is matched against everyone's earlier facts of that metric and
-- scope whose value passes its compare ("nobody has done this since"); since = own reads it
-- against the subject's own last time (stat_facts.ref_*). years_since is the gap the line
-- speaks of, from the first championship race when it's a first: the bigger, the more Crofty.
-- is_own_record marks a record line whose last time was the subject's own: true, but dull.
-- weight is for a random pick: years_since capped at the crofty_weight_cap_years var, 0 for an
-- own record. For a scenario line, scenario_reasons says how plausible it is (join on race_seq,
-- scenario, driver_id).
-- scenario lines (scenario_facts, for next_race) read "if X wins..." and are matched against
-- real facts only.
{%- set columns = 'fact_id, race_seq, season, round, metric, scope, subject_type, subject_id, subject_name, driver_name, value, ref_race_seq, ref_driver' %}
with metrics as (
  select * from {{ ref('crofty_metrics') }}
),

all_facts as (
  select {{ columns }}, cast(null as string) as scenario, cast(null as string) as driver_id, r.race_date, r.race_name, r.circuit_name
  from {{ ref('stat_facts') }}
  join {{ ref('races') }} as r using (race_seq, season, round)
  union all
  select {{ columns }}, scenario, driver_id, n.race_date, n.race_name, n.circuit_name
  from {{ ref('scenario_facts') }}
  join {{ ref('next_race') }} as n using (race_seq, season, round)
),

facts as (
  select f.*
  from all_facts as f
  join metrics as m using (metric)
  where f.season >= m.valid_from
),

matched as (
  select
    f.fact_id,
    array_agg(
      if(p.fact_id is null, null, struct(p.race_seq, p.subject_id, p.subject_name, p.driver_name))
      ignore nulls order by p.race_seq desc limit 1
    )[safe_offset(0)] as prev,
    count(p.fact_id) as prior_count,
    count(distinct if(p.subject_id != f.subject_id, p.subject_id, null)) as prior_others
  from facts as f
  join metrics as m using (metric)
  left join facts as p
    on p.metric = f.metric
    and p.scope = f.scope
    and p.race_seq < f.race_seq
    and p.scenario is null
    and case m.compare
      when '>=' then p.value >= f.value
      when '<=' then p.value <= f.value
      else p.value = f.value
    end
  group by f.fact_id
),

joined as (
  select
    f.*,
    m.since,
    m.decimals,
    m.template,
    m.template_first,
    m.template_if,
    m.template_if_first,
    mt.prior_count,
    mt.prior_others,
    mt.prev.race_seq as prev_race_seq,
    mt.prev.subject_id as prev_subject_id,
    mt.prev.subject_name as prev_subject,
    mt.prev.driver_name as prev_driver,
    pr.season as prev_season,
    pr.race_name as prev_race,
    pr.race_date as prev_date,
    rr.season as ref_season,
    rr.race_name as ref_race,
    rr.race_date as ref_date
  from facts as f
  join metrics as m using (metric)
  join matched as mt using (fact_id)
  left join {{ ref('races') }} as pr on pr.race_seq = mt.prev.race_seq
  left join {{ ref('races') }} as rr on rr.race_seq = f.ref_race_seq
),

spoken as (
  select
    joined.*,
    first_race.race_date as first_race_date,
    if(since = 'own', ref_date, prev_date) as since_date,
    if(decimals = 0, format('%d', cast(value as int64)), format('%.1f', value)) as value_text
  from joined
  cross join (select min(race_date) as race_date from {{ ref('races') }}) as first_race
)

select
  fact_id,
  race_seq,
  season,
  round,
  race_name,
  scenario,
  metric,
  subject_type,
  subject_id,
  subject_name,
  driver_name,
  value,
  prior_count,
  since_date is null as is_first,
  -- A record last matched by the subject itself ("the youngest winner since <themselves>").
  since = 'record' and prev_subject_id = subject_id as is_own_record,
  date_diff(race_date, coalesce(since_date, first_race_date), day) / 365.25 as years_since,
  driver_id,
  if(
    since = 'record' and prev_subject_id = subject_id, 0,
    least(date_diff(race_date, coalesce(since_date, first_race_date), day) / 365.25, {{ var('crofty_weight_cap_years') }})
  ) as weight,
  {%- set fields = {
    'driver': 'driver_name', 'subject': 'subject_name', 'value': 'value_text',
    'nth': ordinal('cast(value as int64)'), 'circuit': 'circuit_name',
    'prev_subject': 'prev_subject', 'prev_driver': 'prev_driver',
    'prev_race': 'prev_race', 'prev_season': 'cast(prev_season as string)',
    'ref_driver': 'ref_driver', 'ref_race': 'ref_race', 'ref_season': 'cast(ref_season as string)',
    'times_nth': ordinal('prior_count + 1'), 'others_nth': ordinal('prior_others + 1')
  } %}
  {%- set ns = namespace(line="if(scenario is null, if(since_date is null, template_first, template), if(since_date is null, template_if_first, template_if))") %}
  {%- for key, expr in fields.items() %}
    {%- set ns.line = "replace(" ~ ns.line ~ ", '{" ~ key ~ "}', coalesce(" ~ expr ~ ", '?'))" %}
  {%- endfor %}
  {{ ns.line }} as line
from spoken
