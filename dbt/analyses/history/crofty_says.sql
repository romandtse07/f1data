-- One Crofty line for a race, picked at random, weighted by years_since: the longer since it
-- last happened, the likelier. The latest race unless vars name one:
--   dbt compile --select crofty_says --vars "{season: 2024, round: 5}"
-- then run target/compiled/f1data/analyses/history/crofty_says.sql.
select season, round, race_name, line, years_since
from {{ ref('crofty_lines') }}
where not is_own_record and scenario is null
{% if var('season', none) is not none %}
  and season = {{ var('season') }} and round = {{ var('round') }}
{% else %}
qualify race_seq = max(race_seq) over ()
{% endif %}
-- Smallest of exponential draws with rate years_since: a pick weighted by it.
order by -ln(1 - rand()) / (years_since + 0.1)
limit 1
