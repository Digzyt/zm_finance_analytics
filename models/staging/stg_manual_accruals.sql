{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_manual_accruals
--
-- Manual accruals. Accrual reclassifications made by hand, outside the pack's own accrual column.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 7 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: period + company_name + account_no. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('manual_accruals', [
    'period',
    'company_name',
    'account_no',
    'description',
    'statement_line_code',
    'accrual_amount_kes',
    'notes',
]) }}
