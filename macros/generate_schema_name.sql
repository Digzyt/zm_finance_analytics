{# =============================================================================
   generate_schema_name — override dbt's default schema-name resolution.

   Default behaviour: when a model/seed has `+schema: bronze_source`, dbt
   prepends the target schema, producing `dbt_dev_bronze_source`. But sources
   use the `schema:` value literally — they look for `bronze_source`. That
   creates a mismatch where seeds land in one place and sources read from
   another.

   This override makes the custom schema name LITERAL — i.e., `+schema: bronze_source`
   creates and reads from `bronze_source` directly. Same on both sides.

   See dbt docs: https://docs.getdbt.com/docs/build/custom-schemas
   ============================================================================= #}

{# schema_prefix: build the whole project into a parallel set of schemas
   without touching the live ones. Empty by default, so normal runs are
   unchanged. Used for the cutover proof:

     dbt build --vars '{tb_source: intake, schema_prefix: sandbox_}'

   lands consolidation -> sandbox_consolidation and so on, so the two routes
   can be diffed mart by mart before anything live is replaced. #}
{% macro generate_schema_name(custom_schema_name, node) -%}

    {%- set prefix = var('schema_prefix', '') -%}
    {%- if custom_schema_name is none -%}
        {{ prefix }}{{ target.schema }}
    {%- else -%}
        {{ prefix }}{{ custom_schema_name | trim }}
    {%- endif -%}

{%- endmacro %}
