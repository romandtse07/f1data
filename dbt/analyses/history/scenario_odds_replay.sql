-- How well scenario_chances would have called past races: every start since the season below,
-- with the odds as they'd have stood before the race (the actual grid, after penalties, where
-- scenario_odds has the qualifying order). Per scenario and chance band, the mean chance
-- against how often it happened, and the Brier score against the field rate's.
-- Try vars with: dbt compile --select scenario_odds_replay --vars "{scenario_odds_decay: 0.85}"
-- The var replay_no_grid: true scores the odds as before qualifying, with no grid.
{%- set starts %}
  (
    select
      race_seq, driver_id, constructor_id,
      {{ 'cast(null as int64)' if var('replay_no_grid', false) else 'grid_effective' }} as grid_effective
    from {{ ref('driver_race') }}
    where season >= 2014
  )
{%- endset %}
with chances as (
  {{ scenario_chances(starts) }}
),

scored as (
  select
    c.scenario,
    c.chance,
    c.p_field,
    cast(case c.scenario
      when 'win' then dr.is_win
      when 'podium' then dr.is_podium
      when 'points' then dr.is_points
      when 'dnf' then dr.is_dnf
    end as int64) as happened
  from chances as c
  join {{ ref('driver_race') }} as dr using (race_seq, driver_id)
  where c.scenario != 'start'
)

select
  scenario,
  band,
  count(*) as starts,
  round(avg(chance), 3) as mean_chance,
  round(avg(happened), 3) as happened_rate,
  round(avg(pow(chance - happened, 2)), 4) as brier,
  round(avg(pow(p_field - happened, 2)), 4) as brier_field_rate
from scored
-- ROLLUP's band = null row is the scenario overall.
cross join unnest([least(floor(chance * 10) / 10, 0.9)]) as band
group by rollup (scenario, band)
having scenario is not null
order by scenario, band nulls first
