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

  A logging hook must never be the reason a run fails, so (review on PR #5):
    * the counting is plain Jinja; only the write is adapter-specific, through
      adapter.dispatch. Postgres has an implementation; any other adapter
      (Fabric, until fabric__log_run_results_write is written) logs a notice
      and skips, rather than running Postgres SQL and failing every run;
    * the data_quality schema is created if it is missing (a fresh database,
      or `dbt seed` before any model has run);
    * the upload lookup reads intake.tb_upload only when tb_source is 'intake'
      and that table exists; otherwise the two upload columns are null.
#}
{% macro log_run_results(results) %}
  {% if execute and flags.WHICH in ['build', 'run', 'test', 'seed'] %}

    {% set counts = {'models_ok': 0, 'models_error': 0, 'models_skipped': 0,
                     'tests_pass': 0, 'tests_warn': 0, 'tests_fail': 0, 'tests_error': 0} %}
    {% set nodes = [] %}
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
      {% do nodes.append({
          'unique_id': r.node.unique_id, 'resource_type': rtype, 'name': r.node.name,
          'status': status, 'failures': r.failures,
          'execution_time': r.execution_time | round(2),
          'message': ((r.message | string)[:500] if r.message is not none else '')}) %}
    {% endfor %}

    {% if counts['models_error'] > 0 or counts['tests_error'] > 0 %}
      {% set overall = 'error' %}
    {% elif counts['tests_fail'] > 0 or counts['tests_warn'] > 0 %}
      {% set overall = 'warn' %}
    {% else %}
      {% set overall = 'success' %}
    {% endif %}

    {% set uploads = none %}
    {% if var('tb_source', 'intake') == 'intake' %}
      {% set uploads = adapter.get_relation(database=target.database, schema='intake', identifier='tb_upload') %}
    {% endif %}

    {% do adapter.dispatch('log_run_results_write', 'zamara_finance')(counts, overall, nodes, uploads) %}

  {% endif %}
{% endmacro %}


{% macro default__log_run_results_write(counts, overall, nodes, uploads) %}
  {% do log('log_run_results: no run-log writer for adapter "' ~ target.type
            ~ '"; skipped (the run itself is unaffected)', info=true) %}
{% endmacro %}


{% macro postgres__log_run_results_write(counts, overall, nodes, uploads) %}
  {# Only when missing: Postgres checks CREATE on the database even for
     "create schema if not exists", and the build role does not hold it, so an
     unconditional create fails every run on the live database. #}
  {% if not adapter.check_schema_exists(target.database, 'data_quality') %}
    {% do adapter.create_schema(api.Relation.create(database=target.database, schema='data_quality')) %}
  {% endif %}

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
    -- Written by Scripts/send_dq_alerts.py: one row per recipient per build
    -- whose alerts were actually sent. dq_alerts and C-33 measure "new" against
    -- the last of these, so a manual build in between cannot swallow an alert.
    create table if not exists data_quality.dq_alert_sent (
        run_id            text,
        recipient_email   text,
        sent_at           timestamptz,
        mode              text,
        new_issues        integer,
        recurring_issues  integer,
        fixed_issues      integer
    );
  {% endset %}
  {% do run_query(create_sql) %}

  {% set node_rows = [] %}
  {% for n in nodes %}
    {% do node_rows.append(
        "('" ~ invocation_id ~ "', '" ~ n.unique_id ~ "', '" ~ n.resource_type ~ "', '" ~ n.name
        ~ "', '" ~ n.status ~ "', " ~ (n.failures if n.failures is not none else 'null')
        ~ ", " ~ n.execution_time ~ ", '" ~ (n.message | replace("'", "''")) ~ "')") %}
  {% endfor %}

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
    {% if uploads is not none %}
        (select to_char(max(period), 'YYYY-MM') from {{ uploads }} where status = 'active'),
        (select string_agg(cast(upload_id as text), ',' order by period)
           from {{ uploads }} where status = 'active')
    {% else %}
        cast(null as text),
        cast(null as text)
    {% endif %}
    on conflict (run_id) do nothing;
    {% if node_rows | length > 0 %}
    insert into data_quality.dq_run_node_log values
    {{ node_rows | join(',\n') }};
    {% endif %}
  {% endset %}
  {% do run_query(insert_sql) %}
  {% do run_query('commit') %}
{% endmacro %}
