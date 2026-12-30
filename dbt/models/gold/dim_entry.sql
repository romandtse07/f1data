-- A car in a session: driver, team, and the team's place in the season's standings.
select
  {{ entry_id('e.session_key', 'e.driver_number') }} as entry_id,
  e.driver_number,
  e.name_acronym as driver,
  e.full_name as driver_name,
  e.team_name as team,
  e.team_season_position,
  e.team_season_points,
  e.grid_position,
  e.finish_position,
  e.finish_position is not null as is_classified,
  e.points,
  e.dnf as is_dnf
from {{ ref('entries') }} as e
join {{ ref('dim_session') }} as s on s.session_id = e.session_key
