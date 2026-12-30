{# The dataset a model names (+schema), as it is: dbt's own macro would make it silver_gold. #}
{% macro generate_schema_name(custom_schema_name=none, node=none) -%}
  {{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
