{{
  config(
    materialized = 'incremental',
    full_refresh = false,
    tags = ['data_quality', 'dq', 'alerts']
  )
}}

-- =============================================================================
-- dq_failure_history — every failed check unit, for every build.
--
-- History, appended on every build and never rebuilt (full_refresh = false).
-- dq_test_failures holds only the latest build; this keeps each build's copy
-- so dq_alerts can tell what is new, worse or fixed since the last build.
-- About 800 rows a build.
-- =============================================================================

select
    cast('{{ invocation_id }}' as {{ dbt.type_string() }})    as run_id,
    cast('{{ run_started_at }}' as {{ dbt.type_timestamp() }}) as built_at,
    test_id,
    block,
    severity,
    period,
    entity,
    unit_type,
    unit_key,
    metric_value,
    threshold,
    fail_reason
from {{ ref('dq_test_failures') }}
