{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_budget_subsidiary
--
-- Subsidiary budget. The same plan one level down: by entity, statement line and month.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 4 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: company_name + statement_line_code + period. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('budget_subsidiary', [
    'company_name',
    'statement_line_code',
    'period',
    'amount_budget_kes',
]) }}
