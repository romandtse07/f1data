{{ config(
    materialized='incremental',
    incremental_strategy='insert_overwrite',
    partition_by=session_partitions(),
    cluster_by=['driver_number'],
    on_schema_change='fail',
) }}
-- The crossing_times UDF's output as is: one row per session and driver, its passes an array
-- (empty if none), so every timed session has rows and insert_overwrite always replaces its
-- partition, in one MERGE. The rows record what was timed (method, line_hash, built_at), which
-- track_crossings_sessions() reads to pick what to time next. Nothing else here calls the UDF.
{% set chosen = track_crossings_sessions(not is_incremental()) %}
{% set session_keys = chosen | map(attribute='session_key') | list %}

select
  s.session_key,
  s.meeting_key,
  s.driver_number,
  l.method,
  l.line_hash,
  {{ function('crossing_times') }}(
    s.t, s.x, s.y, s.tc, s.speed, l.cx, l.cy, l.cs, l.ch, l.lap_length, l.at_m
  ) as passes,
  current_timestamp() as built_at
from {{ ref('track_samples') }} as s
inner join {{ ref('track_lines') }} as l
  on l.meeting_key = s.meeting_key
  and l.method = '{{ var('centerline_method') }}'
where {{ key_filter('s.session_key', session_keys) }}
