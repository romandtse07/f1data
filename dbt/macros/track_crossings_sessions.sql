{% macro track_crossings_sessions() %}
  {#- The sessions a run of track_crossings (re)builds, as a sorted list of ints.
      The session_keys var if given; else every session with location data and a centerline,
      less those already built with all their inputs (has_laps, has_car_data).
      Resolved before the model runs so its scans get a literal IN (...) and prune partitions. -#}
  {% set keys = var('session_keys', none) %}
  {% if keys is not none %}
    {{ return(keys | map('int') | sort | list) }}
  {% endif %}
  {% if not execute %}
    {{ return([]) }}
  {% endif %}
  {% set sql %}
    (
      select session_key from {{ source('openf1', 'sessions') }}
      where meeting_key in (select meeting_key from {{ source('multiviewer', 'track_centerline') }})
    )
    intersect distinct
    (select distinct session_key from {{ source('openf1', 'location') }})
    {% if is_incremental() %}
    except distinct
    (
      select session_key from {{ this }}
      group by session_key
      having logical_and(has_laps and has_car_data)
    )
    {% endif %}
  {% endset %}
  {{ return(run_query(sql).columns[0].values() | map('int') | sort | list) }}
{% endmacro %}


{% macro track_crossings_clear_sessions() %}
  {#- track_crossings' pre-hook: drop the rows of the sessions this run rebuilds. -#}
  {% if is_incremental() %}
    {% set sessions = track_crossings_sessions() %}
    {% if sessions %}
      delete from {{ this }} where session_key in ({{ sessions | join(', ') }})
    {% endif %}
  {% endif %}
{% endmacro %}


{% macro session_filter(sessions) %}
  {#- A literal filter on session_key: partition pruning on the external tables needs one. -#}
  {%- if sessions -%}
    session_key in ({{ sessions | join(', ') }})
  {%- else -%}
    false
  {%- endif -%}
{% endmacro %}
