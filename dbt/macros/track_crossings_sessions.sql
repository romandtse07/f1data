{% macro session_keys_var() %}
  {#- The session_keys var as a list of ints (it may be one key or a list), or none if unset. -#}
  {% set keys = var('session_keys', none) %}
  {% if keys is none %}
    {{ return(none) }}
  {% endif %}
  {% if keys is string or keys is not iterable %}
    {% set keys = [keys] %}
  {% endif %}
  {% set out = [] %}
  {% for k in keys %}
    {% if k is boolean or not (k is integer or (k is string and k.strip().isdigit())) %}
      {{ exceptions.raise_compiler_error("session_keys must be integers; got " ~ k ~ " in " ~ keys) }}
    {% endif %}
    {% do out.append(k | int) %}
  {% endfor %}
  {{ return(out | unique | sort | list) }}
{% endmacro %}


{% macro session_partitions() %}
  {#- One integer-range partition per session_key, so insert_overwrite replaces whole sessions. -#}
  {{ return({
    'field': 'session_key',
    'data_type': 'int64',
    'range': {
      'start': var('session_key_partitions')['start'],
      'end': var('session_key_partitions')['end'],
      'interval': 1,
    },
  }) }}
{% endmacro %}


{% macro key_filter(column, keys) %}
  {#- A literal filter: partition pruning needs one. -#}
  {%- if keys -%}
    {{ column }} in ({{ keys | unique | join(', ') }})
  {%- else -%}
    false
  {%- endif -%}
{% endmacro %}


{% macro _session_rows(sql) %}
  {% set rows = [] %}
  {% for r in run_query(sql).rows %}
    {% do rows.append({'session_key': r['session_key'] | int, 'meeting_key': r['meeting_key'] | int}) %}
  {% endfor %}
  {{ return(rows) }}
{% endmacro %}


{% macro track_samples_sessions(rebuild_all) %}
  {#- The sessions a track_samples run stages, as rows of session_key and meeting_key: the
      session_keys var if set; else all with location data when rebuild_all; else those not
      staged yet, and those staged before their car_data landed that have it now.
      Resolved before the model runs so its scans get literal IN (...) lists. -#}
  {% if not execute %}
    {{ return([]) }}
  {% endif %}
  {% set keys = session_keys_var() %}
  {% set sql %}
    with candidates as (
      select session_key, meeting_key
      from {{ source('openf1', 'sessions') }}
      where session_key in (
          select distinct session_key from {{ source('openf1', 'location') }} where session_key is not null
        )
        {% if keys is not none %}
        and {{ key_filter('session_key', keys) }}
        {% endif %}
    )

    select c.session_key, c.meeting_key
    from candidates as c
    {% if keys is none and not rebuild_all %}
    left join (
      select distinct session_key from {{ source('openf1', 'car_data') }} where session_key is not null
    ) as car on car.session_key = c.session_key
    left join (
      select session_key, logical_and(has_car_data) as has_car_data from {{ this }} group by session_key
    ) as staged on staged.session_key = c.session_key
    where staged.session_key is null
      or (car.session_key is not null and not staged.has_car_data)
    {% endif %}
    order by c.session_key
  {% endset %}
  {{ return(_session_rows(sql)) }}
{% endmacro %}


{% macro track_crossings_sessions(rebuild_all) %}
  {#- The sessions a track_crossings_raw run times, as rows of session_key and meeting_key: of
      the staged sessions whose meeting has a line of the centerline_method var, the session_keys
      var if set; else all when rebuild_all; else those not timed yet, timed with another method
      or line (line_hash), or restaged since. What was timed is read off the table's own rows,
      so a run that fails records nothing. -#}
  {% if not execute %}
    {{ return([]) }}
  {% endif %}
  {% set keys = session_keys_var() %}
  {% set sql %}
    with staged as (
      select session_key, any_value(meeting_key) as meeting_key, max(staged_at) as staged_at
      from {{ ref('track_samples') }}
      {% if keys is not none %}
      where {{ key_filter('session_key', keys) }}
      {% endif %}
      group by session_key
    ),

    lines as (
      select meeting_key, line_hash
      from {{ ref('track_lines') }}
      where method = '{{ var('centerline_method') }}'
    )

    select s.session_key, s.meeting_key
    from staged as s
    inner join lines as l on l.meeting_key = s.meeting_key
    {% if keys is none and not rebuild_all %}
    left join (
      select
        session_key,
        logical_and(method = '{{ var('centerline_method') }}') as same_method,
        array_agg(distinct line_hash) as line_hashes,
        min(built_at) as built_at
      from {{ this }}
      group by session_key
    ) as timed on timed.session_key = s.session_key
    where timed.session_key is null
      or not timed.same_method
      or array_length(timed.line_hashes) != 1
      or timed.line_hashes[offset(0)] != l.line_hash
      or s.staged_at > timed.built_at
    {% endif %}
    order by s.session_key
  {% endset %}
  {{ return(_session_rows(sql)) }}
{% endmacro %}
