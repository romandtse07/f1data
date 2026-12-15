{% macro track_crossings_sessions(rebuild_all) %}
  {#- The sessions a track_crossings run (re)builds: a list of rows with session_key, meeting_key,
      has_laps and has_car_data (whether the session has any laps or car_data at all).

      Only sessions with location data whose meeting has a centerline and segments of the
      centerline_method var. Of those: the session_keys var (a key or a list) if given; else all
      when rebuild_all; else those not in track_crossings_built yet, and those built before their
      laps or car_data landed that now have them. A session with none ever isn't rebuilt again.
      Resolved before the model runs so its scans get literal IN (...) lists and prune partitions. -#}
  {% if not execute %}
    {{ return([]) }}
  {% endif %}
  {% set keys = var('session_keys', none) %}
  {% if keys is not none and (keys is string or keys is not iterable) %}
    {% set keys = [keys] %}
  {% endif %}
  {% set built = adapter.get_relation(this.database, this.schema, 'track_crossings_built') %}
  {% set method = var('centerline_method') %}
  {% set sql %}
    with candidates as (
      select session_key, meeting_key
      from {{ source('openf1', 'sessions') }}
      where meeting_key in (
          select meeting_key from {{ source('multiviewer', 'track_centerline') }} where method = '{{ method }}'
        )
        and meeting_key in (
          select meeting_key from {{ source('multiviewer', 'track_segments') }} where method = '{{ method }}'
        )
        and session_key in (select distinct session_key from {{ source('openf1', 'location') }})
        {% if keys is not none %}
        and session_key in ({{ (keys | map('int') | list + [-1]) | join(', ') }})
        {% endif %}
    ),

    inputs as (
      select
        session_key,
        meeting_key,
        session_key in (select distinct session_key from {{ source('openf1', 'laps') }}) as has_laps,
        session_key in (select distinct session_key from {{ source('openf1', 'car_data') }}) as has_car_data
      from candidates
    )

    select i.session_key, i.meeting_key, i.has_laps, i.has_car_data
    from inputs as i
    {% if keys is none and not rebuild_all and built is not none %}
    left join {{ built }} as b on b.session_key = i.session_key
    where b.session_key is null
      or (i.has_laps and not b.has_laps)
      or (i.has_car_data and not b.has_car_data)
    {% endif %}
    order by i.session_key
  {% endset %}
  {% set rows = [] %}
  {% for r in run_query(sql).rows %}
    {% do rows.append({
      'session_key': r['session_key'] | int,
      'meeting_key': r['meeting_key'] | int,
      'has_laps': r['has_laps'],
      'has_car_data': r['has_car_data'],
    }) %}
  {% endfor %}
  {{ return(rows) }}
{% endmacro %}


{% macro key_filter(column, keys) %}
  {#- A literal filter: partition pruning on the external tables needs one. -#}
  {%- if keys -%}
    {{ column }} in ({{ keys | unique | join(', ') }})
  {%- else -%}
    false
  {%- endif -%}
{% endmacro %}
