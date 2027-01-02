{#
  The gold tables' keys: whole numbers, which a BI tool stores and joins far better than text. They
  read back: a lap_id is session, car (two digits), lap (three).
#}
{% macro entry_id(session_key, driver_number) %}{{ session_key }} * 100 + {{ driver_number }}{% endmacro %}

{% macro lap_id(session_key, driver_number, lap_number) %}({{ session_key }} * 100 + {{ driver_number }}) * 1000 + {{ lap_number }}{% endmacro %}

{% macro segment_id(meeting_key, segment) %}{{ meeting_key }} * 100 + {{ segment }}{% endmacro %}

{% macro sector_id(meeting_key, sector) %}{{ meeting_key }} * 10 + {{ sector }}{% endmacro %}
