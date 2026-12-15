{{ config(
    materialized='incremental',
    unique_key='session_key',
    on_schema_change='fail',
) }}
-- depends_on: {{ ref('track_crossings') }}
-- track_crossings_sessions() reads these only at run time; declare them for dbt's graph.
-- depends_on: {{ source('openf1', 'sessions') }}, {{ source('openf1', 'laps') }}, {{ source('openf1', 'location') }}
-- depends_on: {{ source('openf1', 'car_data') }}, {{ source('multiviewer', 'track_centerline') }}, {{ source('multiviewer', 'track_segments') }}
-- The sessions track_crossings has built, and whether each had laps and car_data then:
-- track_crossings_sessions() reads it to skip them, including sessions that gave no passes.
-- Runs after track_crossings and picks the same sessions, since this table hasn't changed between.
{% set sessions = track_crossings_sessions(not is_incremental()) %}

{% if sessions %}
select
  session_key,
  meeting_key,
  '{{ var('centerline_method') }}' as method,
  has_laps,
  has_car_data,
  current_timestamp() as built_at
from unnest([
  {%- for s in sessions %}
  struct({{ s.session_key }} as session_key, {{ s.meeting_key }} as meeting_key, {{ s.has_laps }} as has_laps, {{ s.has_car_data }} as has_car_data){{ ',' if not loop.last }}
  {%- endfor %}
])
{% else %}
select
  cast(null as int64) as session_key,
  cast(null as int64) as meeting_key,
  cast(null as string) as method,
  cast(null as bool) as has_laps,
  cast(null as bool) as has_car_data,
  cast(null as timestamp) as built_at
limit 0
{% endif %}
