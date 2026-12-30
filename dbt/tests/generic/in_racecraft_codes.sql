{#
  Fails for each value of the column that racecraft_codes doesn't list under field: every code
  the racecraft models emit is described there.
#}
{% test in_racecraft_codes(model, column_name, field, or_field=none) %}
select {{ column_name }} as code, count(*) as n
from {{ model }}
where {{ column_name }} is not null
  and {{ column_name }} not in (
    select code from {{ ref('racecraft_codes') }} where field in ('{{ field }}'{% if or_field %}, '{{ or_field }}'{% endif %})
  )
group by 1
{% endtest %}
