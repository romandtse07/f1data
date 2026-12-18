{#
  Routes each model to its domain dataset, <profile dataset>_<+schema> (silver_track_position),
  one per subject area. Those datasets come from tofu (silver_domains in
  infra/terraform/bigquery.tf); dbt can't create one, so a model folder without +schema, or
  with a domain tofu lacks, fails instead of landing in a dataset nobody made.
  Tests and other nodes that write nothing keep the profile's dataset.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
  {%- if custom_schema_name is not none -%}
    {{ target.schema }}_{{ custom_schema_name | trim }}
  {%- elif node.resource_type in ['model', 'seed', 'snapshot'] -%}
    {{ exceptions.raise_compiler_error(
        node.resource_type ~ " " ~ node.name ~ " has no +schema: give its folder a silver domain in dbt_project.yml"
    ) }}
  {%- else -%}
    {{ target.schema }}
  {%- endif -%}
{%- endmacro %}
