{{
  config(
    materialized = 'incremental',
    full_refresh = false,
    tags = ['data_quality', 'dq', 'alerts']
  )
}}

-- =============================================================================
-- dq_alert_runs — one row per build that re-ran the data quality checks.
--
-- History, appended on every build and never rebuilt (full_refresh = false, so
-- even `dbt build --full-refresh` keeps it). dq_alerts uses it to find the
-- previous build to compare against. It is kept apart from dq_failure_history
-- so that a build with no failures at all is still recorded.
-- =============================================================================

select
    cast('{{ invocation_id }}' as {{ dbt.type_string() }})    as run_id,
    cast('{{ run_started_at }}' as {{ dbt.type_timestamp() }}) as built_at,
    count(*)                                                    as units_failed
from {{ ref('dq_test_failures') }}
