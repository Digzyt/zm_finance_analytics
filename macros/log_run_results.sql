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


{% macro fabric__log_run_results_write(counts, overall, nodes, uploads) %}
  {#
    The same two history tables plus the alert baseline, on SQL in Microsoft
    Fabric. Written against the WAREHOUSE surface, which is narrower than SQL
    database in Fabric, so it runs on either.

    Five things differ from the Postgres implementation, and none is cosmetic:

      * `datetimeoffset` cannot be persisted in a Fabric warehouse. The
        timestamps are `datetime2` holding UTC, so `started_at` is converted
        rather than stored with its offset. Readers must treat these as UTC;
        on Postgres the column knows its own zone and here it does not.
      * There is no `create table if not exists`, and `create table` must
        begin a batch, so each one is guarded on sys.tables and run through
        `exec`.
      * No primary key. Fabric does not enforce key constraints, so declaring
        one would state something untrue. The `if not exists` around the
        insert is what actually keeps a run from being logged twice.
      * No `on conflict do nothing`.
      * `insert ... values` takes at most 1000 rows per statement, and a build
        of this project produces more nodes than that, so the node rows go in
        batches.

    `create schema` says `authorization dbo` deliberately. dbt's own
    `fabric__create_schema` emits a bare `EXEC('CREATE SCHEMA [x]')`, which
    fails for a service principal with "Principal '<guid>@<tenant>' could not
    be resolved ... Server identity is not configured" -- and a service
    principal is exactly what a scheduled Fabric job runs as.
  #}

  {% set create_sql %}
    if not exists (select 1 from sys.schemas where name = 'data_quality')
        exec('create schema data_quality authorization dbo');

    if not exists (select 1 from sys.tables t
                   join sys.schemas s on s.schema_id = t.schema_id
                   where s.name = 'data_quality' and t.name = 'dq_run_log')
    exec('create table data_quality.dq_run_log (
        run_id            varchar(64)  not null,
        command           varchar(32),
        target_name       varchar(64),
        invoked_by        varchar(256),
        started_at        datetime2(6),
        finished_at       datetime2(6),
        models_ok         int,
        models_error      int,
        models_skipped    int,
        tests_pass        int,
        tests_warn        int,
        tests_fail        int,
        tests_error       int,
        overall_status    varchar(16),
        latest_tb_period  varchar(7),
        active_upload_ids varchar(max)
    )');

    if not exists (select 1 from sys.tables t
                   join sys.schemas s on s.schema_id = t.schema_id
                   where s.name = 'data_quality' and t.name = 'dq_run_node_log')
    exec('create table data_quality.dq_run_node_log (
        run_id            varchar(64),
        unique_id         varchar(512),
        resource_type     varchar(32),
        node_name         varchar(512),
        status            varchar(32),
        failures          int,
        execution_time_s  decimal(10, 2),
        message           varchar(max)
    )');

    -- Written by Scripts/send_dq_alerts.py: one row per recipient per build
    -- whose alerts were actually sent. dq_alerts and C-33 measure "new"
    -- against the last of these, so a manual build in between cannot swallow
    -- an alert. Without this table the baseline is empty and every issue
    -- looks new on every run.
    if not exists (select 1 from sys.tables t
                   join sys.schemas s on s.schema_id = t.schema_id
                   where s.name = 'data_quality' and t.name = 'dq_alert_sent')
    exec('create table data_quality.dq_alert_sent (
        run_id            varchar(64),
        recipient_email   varchar(256),
        sent_at           datetime2(6),
        mode              varchar(32),
        new_issues        int,
        recurring_issues  int,
        fixed_issues      int
    )');
  {% endset %}
  {% do run_query(create_sql) %}

  {# A fabric target has no `user`. The identity that ran the build is the
     service principal, so fall back to its client id -- an application id,
     not a secret. #}
  {% if target.user %}
    {% set invoked_by = target.user | string %}
  {% elif target.client_id %}
    {% set invoked_by = target.client_id | string %}
  {% else %}
    {% set invoked_by = '' %}
  {% endif %}

  {% set insert_sql %}
    if not exists (select 1 from data_quality.dq_run_log
                   where run_id = '{{ invocation_id }}')
    insert into data_quality.dq_run_log
    select
        '{{ invocation_id }}',
        '{{ flags.WHICH }}',
        '{{ target.name }}',
        '{{ invoked_by | replace("'", "''") }}',
        -- dbt renders run_started_at with an offset; cast through
        -- datetimeoffset (legal in session, just not on disk) and land UTC.
        cast(switchoffset(cast('{{ run_started_at }}' as datetimeoffset), 0)
             as datetime2(6)),
        sysutcdatetime(),
        {{ counts['models_ok'] }}, {{ counts['models_error'] }}, {{ counts['models_skipped'] }},
        {{ counts['tests_pass'] }}, {{ counts['tests_warn'] }}, {{ counts['tests_fail'] }}, {{ counts['tests_error'] }},
        '{{ overall }}',
    {% if uploads is not none %}
        (select convert(varchar(7), max(period), 126) from {{ uploads }} where status = 'active'),
        -- `lower` is not cosmetic: T-SQL renders a uniqueidentifier in
        -- upper case and PostgreSQL renders a uuid in lower case, and this
        -- database is BIN2 (case-sensitive), so the two spellings of the same
        -- id would not compare equal.
        (select string_agg(lower(cast(upload_id as varchar(36))), ',')
                    within group (order by period)
           from {{ uploads }} where status = 'active')
    {% else %}
        cast(null as varchar(7)),
        cast(null as varchar(max))
    {% endif %}
    ;
  {% endset %}
  {% do run_query(insert_sql) %}

  {% set node_rows = [] %}
  {% for n in nodes %}
    {% do node_rows.append(
        "('" ~ invocation_id ~ "', '" ~ (n.unique_id | replace("'", "''"))
        ~ "', '" ~ n.resource_type ~ "', '" ~ (n.name | replace("'", "''"))
        ~ "', '" ~ n.status ~ "', " ~ (n.failures if n.failures is not none else 'null')
        ~ ", " ~ n.execution_time ~ ", '" ~ (n.message | replace("'", "''")) ~ "')") %}
  {% endfor %}

  {# At most 1000 rows per `insert ... values` on Fabric, and a full build of
     this project has more nodes than that. The size is a var so the chunking
     path can be exercised on a small run:
         dbt seed --vars '{run_log_node_batch: 2}'  #}
  {% for chunk in node_rows | batch(var('run_log_node_batch', 500) | int) %}
    {% set node_sql %}
      insert into data_quality.dq_run_node_log values
      {{ chunk | join(',\n') }};
    {% endset %}
    {% do run_query(node_sql) %}
  {% endfor %}
{% endmacro %}
