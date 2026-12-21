{# An integer as English ordinal text: 1st, 2nd, 3rd, 11th, 22nd. #}
{% macro ordinal(n) -%}
concat(cast({{ n }} as string), case
  when mod({{ n }}, 100) between 11 and 13 then 'th'
  when mod({{ n }}, 10) = 1 then 'st'
  when mod({{ n }}, 10) = 2 then 'nd'
  when mod({{ n }}, 10) = 3 then 'rd'
  else 'th'
end)
{%- endmacro %}
