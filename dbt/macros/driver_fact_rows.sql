{#
  The driver facts of stat_facts, from any relation with driver_race's columns: driver_race
  itself, or driver_race_scenarios (whose `scenario` passes through as an extra column).
  One row per metric whose value isn't null; see crofty_metrics for each metric.
#}
{% macro driver_fact_rows(relation, extra=[]) %}
  select
    dr.race_seq,
    {%- for column in extra %}
    dr.{{ column }},
    {%- endfor %}
    f.metric,
    f.scope,
    'driver' as subject_type,
    dr.driver_id as subject_id,
    dr.driver_name as subject_name,
    dr.driver_name,
    f.value,
    f.ref_race_seq,
    if(f.ref_race_seq is null, null, dr.driver_name) as ref_driver
  from {{ relation }} as dr
  cross join unnest([
    struct(
      'win_from_grid' as metric, '-' as scope, cast(if(dr.is_win, dr.grid_effective, null) as float64) as value,
      cast(null as int64) as ref_race_seq
    ),
    ('podium_from_grid', '-', if(dr.is_podium, dr.grid_effective, null), null),
    ('win_streak', '-', if(dr.is_win and dr.win_streak >= 2, dr.win_streak, null), null),
    ('podium_streak', '-', if(dr.is_podium and dr.podium_streak >= 2, dr.podium_streak, null), null),
    ('points_streak', '-', if(dr.is_points and dr.points_streak >= 2, dr.points_streak, null), null),
    -- Starts since the last win, this one included; back-to-back wins aren't a drought.
    (
      'win_drought', '-',
      if(dr.is_win and dr.start_number - dr.prev_win_start > 1, dr.start_number - dr.prev_win_start, null),
      dr.prev_win_race_seq
    ),
    ('first_win_start', '-', if(dr.is_win and dr.career_wins = 1, dr.start_number, null), null),
    ('win_number', '-', if(dr.is_win, dr.career_wins, null), null),
    ('youngest_winner', '-', if(dr.is_win, dr.age_years, null), null),
    ('oldest_winner', '-', if(dr.is_win, dr.age_years, null), null),
    ('youngest_podium', '-', if(dr.is_podium, dr.age_years, null), null),
    ('oldest_podium', '-', if(dr.is_podium, dr.age_years, null), null),
    ('circuit_wins', dr.circuit_id, if(dr.is_win and dr.circuit_wins >= 2, dr.circuit_wins, null), null),
    -- Every 50th start.
    ('start_number', '-', if(mod(dr.start_number, 50) = 0, dr.start_number, null), null),
    ('season_dnfs', '-', if(dr.is_dnf and dr.season_dnfs >= 2, dr.season_dnfs, null), null),
    ('dnf_streak', '-', if(dr.is_dnf and dr.dnf_streak >= 2, dr.dnf_streak, null), null),
    ('dnf_number', '-', if(dr.is_dnf, dr.career_dnfs, null), null),
    -- Out before completing a lap.
    ('lap1_dnfs', '-', if(dr.is_dnf and dr.laps = 0, dr.career_lap1_dnfs, null), null)
  ]) as f
  where f.value is not null
{% endmacro %}
