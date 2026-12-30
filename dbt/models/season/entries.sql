-- Every car in every session: who drove it, for whom, and where the team is in that season's standings,
-- for the facts to join on entry_key.
with results as (
  select r.*, extract(year from s.date_start) as year, s.session_type, d.team_name
  from {{ ref('stg_openf1__session_result') }} as r
  join {{ ref('stg_openf1__sessions') }} as s using (session_key)
  join {{ ref('stg_openf1__drivers') }} as d using (session_key, driver_number)
),

-- Races and sprints so far. Level teams share a place; no countback on wins.
standings as (
  select year, team_name, sum(points) as team_season_points, rank() over (partition by year order by sum(points) desc) as team_season_position
  from results
  where session_type = 'Race' and team_name is not null
  group by 1, 2
)

select
  format('%d-%d', d.session_key, d.driver_number) as entry_key,
  d.session_key,
  d.driver_number,
  d.name_acronym,
  d.full_name,
  d.team_name,
  t.team_season_position,
  t.team_season_points,
  e.grid_position,
  r.position as finish_position,
  r.points,
  r.dnf
from {{ ref('stg_openf1__drivers') }} as d
join {{ ref('stg_openf1__sessions') }} as s using (session_key)
left join standings as t on t.year = extract(year from s.date_start) and t.team_name = d.team_name
left join {{ ref('race_ends') }} as e on e.session_key = d.session_key and e.driver_number = d.driver_number
left join {{ ref('stg_openf1__session_result') }} as r on r.session_key = d.session_key and r.driver_number = d.driver_number
