-- A car in a session: driver, team, both their places in the season's standings, and how it ended.
select
  {{ entry_id('e.session_key', 'e.driver_number') }} as entry_id,
  e.driver_number,
  e.name_acronym as driver,
  initcap(e.full_name, " '-") as driver_name,
  e.team_name as team,
  e.team_season_position,
  e.team_season_points,
  e.driver_season_position,
  e.driver_season_points,
  e.grid_position,
  e.finish_position,
  e.finish_position is not null as is_classified,
  e.points,
  e.dnf as is_dnf,
  e.dns as is_dns,
  e.dsq as is_disqualified,
  t.category as retirement_category,
  t.certainty as retirement_certainty,
  t.cause as retirement_cause
from {{ ref('entries') }} as e
join {{ ref('dim_session') }} as s on s.session_id = e.session_key
left join {{ ref('retirements') }} as t on t.session_key = e.session_key and t.driver_number = e.driver_number
