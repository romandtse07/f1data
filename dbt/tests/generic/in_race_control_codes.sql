{#
  Fails for each value of the column that race_control_codes doesn't list under field: every
  code the race_control models emit is described there.
#}
{% test in_race_control_codes(model, column_name, field) %}
select {{ column_name }} as code, count(*) as n
from {{ model }}
where {{ column_name }} is not null
  and {{ column_name }} not in (
    select code from {{ ref('race_control_codes') }} where field = '{{ field }}'
  )
group by 1
{% endtest %}
