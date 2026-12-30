{#
  Names each model and seed's table <domain>__<name>, the domain being its folder:
  models/strategy/stint_laps is strategy__stint_laps. Everything but gold builds into the one
  dataset in profiles.yml, so a new domain is only a new folder. Staging models are named by source
  already (stg_openf1__laps), and gold's by their part in the star (dim_, fact_): both keep their names. ref() takes the model's own name, as ever.
  A model or seed outside a folder fails instead of landing without a domain.
#}
{% macro generate_alias_name(custom_alias_name=none, node=none) -%}
  {%- set name = (custom_alias_name or node.name) | trim -%}
  {%- if node.resource_type not in ['model', 'seed', 'snapshot'] -%}
    {{ name }}
  {%- elif node.fqn | length < 3 -%}
    {{ exceptions.raise_compiler_error(
        node.resource_type ~ " " ~ node.name ~ " is in no domain folder: put it in one, its table is named after it"
    ) }}
  {%- elif node.fqn[1] in ['staging', 'gold'] -%}
    {{ name }}
  {%- else -%}
    {{ node.fqn[1] }}__{{ name }}
  {%- endif -%}
{%- endmacro %}
