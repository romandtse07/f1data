{#
  Fails for each value of the column that fia_document_codes doesn't list under field. The codes
  come from f1data.fia.document_index, which the seed repeats.
#}
{% test in_fia_document_codes(model, column_name, field) %}
select {{ column_name }} as code, count(*) as n
from {{ model }}
where {{ column_name }} is not null
  and {{ column_name }} not in (
    select code from {{ ref('fia_document_codes') }} where field = '{{ field }}'
  )
group by 1
{% endtest %}
