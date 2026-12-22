-- Why a next_race scenario is worth bringing up, one row per driver, scenario and reason, with a
-- score from 0 (don't) to 1. How the reasons combine is the reader's call (an app); a new kind
-- of reason (news...) is one more union branch.
--   odds: the chance from macro scenario_chances (form, and the grid slot once qualifying is
--     in), calibrated on history (analyses/history/scenario_odds_replay).
--   tier: the tier_scores seed for the team's team_tiers tier (front / mid / back), loose and
--     colloquial: a midfield podium is worth saying, a backmarker win isn't. note: the tier.
{%- set entries %}
  (select distinct race_seq, driver_id, constructor_id, grid_effective from {{ ref('driver_race_scenarios') }})
{%- endset %}
with odds as (
  {{ scenario_chances(entries) }}
),

entries as (
  select distinct race_seq, scenario, driver_id, constructor_id
  from {{ ref('driver_race_scenarios') }}
)

select race_seq, driver_id, scenario, 'odds' as reason, chance as score, cast(null as string) as note
from odds
union all
select e.race_seq, e.driver_id, e.scenario, 'tier', ts.score, t.tier
from entries as e
join {{ ref('team_tiers') }} as t using (race_seq, constructor_id)
join {{ ref('tier_scores') }} as ts on ts.tier = t.tier and ts.scenario = e.scenario
