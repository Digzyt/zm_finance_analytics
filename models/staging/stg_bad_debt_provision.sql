{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_bad_debt_provision
--
-- Bad debt provision. The provision by ageing band, by entity and month.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 5 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: period + company_name + statement_line + days_past_due. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('bad_debt_provision', [
    'period',
    'company_name',
    'statement_line',
    'days_past_due',
    'amount_kes',
]) }}
