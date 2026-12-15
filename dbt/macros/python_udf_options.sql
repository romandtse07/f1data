{% macro bigquery__get_function_python_options() %}
  {#- dbt-bigquery's version, plus any options under the function's meta.python_options
      (container_cpu, container_memory, max_batching_rows): dbt itself only passes
      runtime_version, entry_point and packages. -#}
  {% set extra = (model.config.get('meta') or {}).get('python_options') or {} %}
    OPTIONS(
        runtime_version = "{{ 'python-' ~ model.config.get('runtime_version') }}",
        entry_point = "{{ model.config.get('entry_point') }}"
        {%- if model.config.get('packages') %},
        packages = [{% for pkg in model.config.get('packages') %}'{{ pkg }}'{% if not loop.last %}, {% endif %}{% endfor %}]
        {%- endif %}
        {%- for key, value in extra.items() %},
        {{ key }} = {{ "'" ~ value ~ "'" if value is string else value }}
        {%- endfor %}
    )
{% endmacro %}
