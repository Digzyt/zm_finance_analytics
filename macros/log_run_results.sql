{#
  log_run_results — record every dbt run, and every node in it, against its
  run_id (dbt's invocation_id). Called from the on-run-end hook in
  dbt_project.yml.

  Two tables in the data_quality schema, created on first use and appended to
  on every build / run / test / seed (never on compile or docs):

    dq_run_log       one row per run: when, who, what command, how many models
                     and tests passed / warned / failed, the overall status, the
                     latest trial-balance period and the intake upload_ids the
                     run read. "Which pack produced these numbers, and did the
                     build that loaded them succeed?" becomes a query.
    dq_run_node_log  one row per model, seed and test in the run: status,
                     failing-row count, time taken and the message.

  These are history, not models: dbt never drops them, so runs accumulate.
  Power BI reads the latest dq_run_log row for "data refreshed / last build".
#}
{% macro log_run_results(results) %}
  {% if execute and flags.WHICH in ['build', 'run', 'test', 'seed'] %}

    {% set create_sql %}
      create table if not exists data_quality.dq_run_log (
          run_id            text primary key,
          command           text,
          target_name       text,
          invoked_by        text,
          started_at        timestamptz,
          finished_at       timestamptz,
          models_ok         integer,
          models_error      integer,
          models_skipped    integer,
          tests_pass        integer,
          tests_warn        integer,
          tests_fail        integer,
          tests_error       integer,
          overall_status    text,
          latest_tb_period  text,
          active_upload_ids text
      );
      create table if not exists data_quality.dq_run_node_log (
          run_id            text,
          unique_id         text,
          resource_type     text,
          node_name         text,
          status            text,
          failures          integer,
          execution_time_s  numeric(10, 2),
          message           text
      );
    {% endset %}
    {% do run_query(create_sql) %}

    {% set counts = {'models_ok': 0, 'models_error': 0, 'models_skipped': 0,
                     'tests_pass': 0, 'tests_warn': 0, 'tests_fail': 0, 'tests_error': 0} %}
    {% set node_rows = [] %}
    {% for r in results %}
      {% set status = r.status | string | lower %}
      {% set rtype = r.node.resource_type | string | lower %}
      {% if rtype == 'test' %}
        {% if status in ['pass', 'warn', 'fail', 'error'] %}
          {% do counts.update({'tests_' ~ status: counts['tests_' ~ status] + 1}) %}
        {% endif %}
      {% elif rtype in ['model', 'seed', 'snapshot'] %}
        {% if status == 'success' %}
          {% do counts.update({'models_ok': counts['models_ok'] + 1}) %}
        {% elif status == 'error' %}
          {% do counts.update({'models_error': counts['models_error'] + 1}) %}
        {% elif status == 'skipped' %}
          {% do counts.update({'models_skipped': counts['models_skipped'] + 1}) %}
        {% endif %}
      {% endif %}
      {% set message = (r.message | string)[:500] | replace("'", "''") if r.message is not none else '' %}
      {% do node_rows.append(
          "('" ~ invocation_id ~ "', '" ~ r.node.unique_id ~ "', '" ~ rtype ~ "', '" ~ r.node.name
          ~ "', '" ~ status ~ "', " ~ (r.failures if r.failures is not none else 'null')
          ~ ", " ~ (r.execution_time | round(2)) ~ ", '" ~ message ~ "')") %}
    {% endfor %}

    {% if counts['models_error'] > 0 or counts['tests_error'] > 0 %}
      {% set overall = 'error' %}
    {% elif counts['tests_fail'] > 0 or counts['tests_warn'] > 0 %}
      {% set overall = 'warn' %}
    {% else %}
      {% set overall = 'success' %}
    {% endif %}

    {% set insert_sql %}
      insert into data_quality.dq_run_log
      select
          '{{ invocation_id }}',
          '{{ flags.WHICH }}',
          '{{ target.name }}',
          '{{ target.user }}',
          cast('{{ run_started_at }}' as timestamptz),
          now(),
          {{ counts['models_ok'] }}, {{ counts['models_error'] }}, {{ counts['models_skipped'] }},
          {{ counts['tests_pass'] }}, {{ counts['tests_warn'] }}, {{ counts['tests_fail'] }}, {{ counts['tests_error'] }},
          '{{ overall }}',
          (select to_char(max(period), 'YYYY-MM') from intake.tb_upload where status = 'active'),
          (select string_agg(cast(upload_id as text), ',' order by period)
             from intake.tb_upload where status = 'active')
      on conflict (run_id) do nothing;
      {% if node_rows | length > 0 %}
      insert into data_quality.dq_run_node_log values
      {{ node_rows | join(',\n') }};
      {% endif %}
    {% endset %}
    {% do run_query(insert_sql) %}
    {% do run_query('commit') %}

  {% endif %}
{% endmacro %}
