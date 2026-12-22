{#- A lap time string, "1:23.456" or "83.456", in seconds; null when it isn't one. -#}
{% macro lap_seconds(text) -%}
  if(
    strpos({{ text }}, ':') > 0,
    safe_cast(split({{ text }}, ':')[safe_offset(0)] as int64) * 60 + safe_cast(split({{ text }}, ':')[safe_offset(1)] as float64),
    safe_cast({{ text }} as float64)
  )
{%- endmacro %}
