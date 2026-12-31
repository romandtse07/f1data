{# The date at the track: a race in Las Vegas on Saturday night is on Sunday in UTC. gmt_offset is '-05:00:00'. #}
{% macro local_date(ts, gmt_offset) %}date({{ ts }}, if(starts_with({{ gmt_offset }}, '-'), left({{ gmt_offset }}, 6), concat('+', left({{ gmt_offset }}, 5)))){% endmacro %}
