{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_budget
--
-- Group budget. The Group budget by report line and month, against which the Group P&L reports variance.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 3 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: report_line_code + period. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('budget', [
    'report_line_code',
    'period',
    'amount_budget_kes',
]) }}
