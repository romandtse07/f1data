{#
  Drops the tables and views in dbt's datasets that no model, seed or snapshot builds any more:
  left behind by a renamed or deleted model, or by a folder moved to another domain.
  Scans every dataset the project builds into, plus the profile's own dataset (the retired
  single silver) while it exists; a domain no model builds into any more isn't scanned.
  These datasets are dbt's alone: anything in them no node builds, a table made by hand
  included, is dead. Datasets themselves are tofu's (silver_domains), never dropped here.

    dbt run-operation drop_dead_relations                          # lists them
    dbt run-operation drop_dead_relations --args "{dry_run: false}"  # drops them
#}
{% macro drop_dead_relations(dry_run=true) %}
  {% if not execute %}{{ return(none) }}{% endif %}

  {% set live = [] %}
  {% set schemas = [target.schema] %}
  {% for node in graph.nodes.values()
       if node.resource_type in ['model', 'seed', 'snapshot'] and node.config.enabled %}
    {% do live.append((node.schema ~ '.' ~ node.alias) | lower) %}
    {% if node.schema not in schemas %}{% do schemas.append(node.schema) %}{% endif %}
  {% endfor %}

  {% set dead = [] %}
  {% for schema in schemas if adapter.check_schema_exists(target.database, schema) %}
    {% set listed = run_query(
        "select table_name, table_type from `" ~ target.database ~ "`.`" ~ schema
        ~ "`.INFORMATION_SCHEMA.TABLES order by table_name") %}
    {% for row in listed.rows if (schema ~ '.' ~ row['table_name']) | lower not in live %}
      {% do dead.append(api.Relation.create(
          database=target.database, schema=schema, identifier=row['table_name'],
          type={'VIEW': 'view', 'MATERIALIZED VIEW': 'materialized_view'}.get(row['table_type'], 'table'))) %}
    {% endfor %}
  {% endfor %}

  {% if not dead %}
    {{ log('No dead relations in ' ~ schemas | join(', '), info=true) }}
  {% endif %}
  {% for relation in dead %}
    {% if dry_run %}
      {{ log('Would drop ' ~ relation.type ~ ' ' ~ relation, info=true) }}
    {% else %}
      {{ log('Dropping ' ~ relation.type ~ ' ' ~ relation, info=true) }}
      {% do adapter.drop_relation(relation) %}
    {% endif %}
  {% endfor %}
{% endmacro %}
