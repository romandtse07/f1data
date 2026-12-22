{#-
  The chance of each scenario for each row of targets (race_seq, driver_id, constructor_id,
  grid_effective), from driver_race before that race_seq. One formula for every scenario: an
  outcome flag of driver_race, unpivoted.

  - form: the driver's rate, plus the constructor's (weighted by scenario_odds_team_weight),
    over races weighted scenario_odds_decay ** races-ago, pulled toward the field's rate by
    scenario_odds_prior weighted starts. Outcomes with little history lean on the field rate.
  - grid: with a grid_effective, the field's rate from that grid slot (weighted by
    scenario_odds_grid_decay). Form and grid each move the field rate's log-odds by their own
    weight (scenario_odds_form_weight, scenario_odds_grid_weight): weights adding up to more
    than 1 let two views that agree sharpen each other. Before qualifying (no grid), form
    alone moves it, by scenario_odds_form_weight_no_grid.
  - Scaled so the field's chances add up to the field rate times the number of targets (one
    winner, three podiums...), capped at 1. start is 1.

  Form carries over poorly across a rules change (2027): not handled.
-#}
{% macro scenario_chances(targets) %}
{%- set outcomes = {'win': 'is_win', 'podium': 'is_podium', 'points': 'is_points', 'dnf': 'is_dnf'} %}
{%- set decay = var('scenario_odds_decay') %}
{%- set grid_decay = var('scenario_odds_grid_decay') %}
{%- set prior = var('scenario_odds_prior') %}
with odds_targets as (
  select race_seq, driver_id, constructor_id, grid_effective from {{ targets }}
),

odds_outcomes as (
  select dr.race_seq, dr.driver_id, dr.constructor_id, dr.grid_effective, o.scenario, o.happened
  from {{ ref('driver_race') }} as dr
  cross join unnest([
    {%- for scenario, flag in outcomes.items() %}
    struct('{{ scenario }}' as scenario, dr.{{ flag }} as happened){{ ',' if not loop.last }}
    {%- endfor %}
  ]) as o
),

-- Each target race's history, as far back as a weight is still worth counting (0.001).
odds_history as (
  select
    t.race_seq as target_seq,
    o.*,
    pow({{ decay }}, t.race_seq - o.race_seq) as w,
    pow({{ grid_decay }}, t.race_seq - o.race_seq) as gw
  from (select distinct race_seq from odds_targets) as t
  join odds_outcomes as o
    on o.race_seq < t.race_seq
    and t.race_seq - o.race_seq <= ln(0.001) / ln(greatest({{ decay }}, {{ grid_decay }}))
),

odds_field as (
  select target_seq, scenario, sum(w * cast(happened as int64)) / sum(w) as p_field
  from odds_history
  group by 1, 2
),

odds_driver as (
  select target_seq, driver_id, scenario, sum(w * cast(happened as int64)) as y, sum(w) as n
  from odds_history
  group by 1, 2, 3
),

odds_team as (
  select target_seq, constructor_id, scenario, sum(w * cast(happened as int64)) as y, sum(w) as n
  from odds_history
  group by 1, 2, 3
),

odds_grid as (
  select target_seq, grid_effective, scenario, sum(gw * cast(happened as int64)) as y, sum(gw) as n
  from odds_history
  group by 1, 2, 3
),

odds_raw as (
  select
    t.race_seq,
    t.driver_id,
    f.scenario,
    f.p_field,
    (
      coalesce(d.y, 0) + {{ var('scenario_odds_team_weight') }} * coalesce(tm.y, 0) + {{ prior }} * f.p_field
    ) / (
      coalesce(d.n, 0) + {{ var('scenario_odds_team_weight') }} * coalesce(tm.n, 0) + {{ prior }}
    ) as p_form,
    if(t.grid_effective is null, null, (coalesce(g.y, 0) + {{ prior }} * f.p_field) / (coalesce(g.n, 0) + {{ prior }}))
      as p_grid
  from odds_targets as t
  join odds_field as f on f.target_seq = t.race_seq
  left join odds_driver as d on d.target_seq = t.race_seq and d.driver_id = t.driver_id and d.scenario = f.scenario
  left join odds_team as tm
    on tm.target_seq = t.race_seq and tm.constructor_id = t.constructor_id and tm.scenario = f.scenario
  left join odds_grid as g
    on g.target_seq = t.race_seq and g.grid_effective = t.grid_effective and g.scenario = f.scenario
),

odds_blended as (
  select
    *,
    1 / (1 + exp(-(
      {{ logit('p_field') }}
      + if(
        p_grid is null,
        {{ var('scenario_odds_form_weight_no_grid') }} * ({{ logit('p_form') }} - {{ logit('p_field') }}),
        {{ var('scenario_odds_form_weight') }} * ({{ logit('p_form') }} - {{ logit('p_field') }})
          + {{ var('scenario_odds_grid_weight') }} * ({{ logit('p_grid') }} - {{ logit('p_field') }})
      )
    ))) as p
  from odds_raw
)

select
  race_seq,
  driver_id,
  scenario,
  p_field,
  p_form,
  p_grid,
  least(1, p * p_field * count(*) over race_scenario / sum(p) over race_scenario) as chance
from odds_blended
window race_scenario as (partition by race_seq, scenario)
union all
select race_seq, driver_id, 'start', 1.0, 1.0, cast(null as float64), 1.0
from odds_targets
{% endmacro %}

{% macro logit(p) -%}
  ln(least(greatest({{ p }}, 1e-4), 1 - 1e-4) / (1 - least(greatest({{ p }}, 1e-4), 1 - 1e-4)))
{%- endmacro %}
