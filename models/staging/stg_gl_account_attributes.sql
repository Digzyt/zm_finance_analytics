{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_gl_account_attributes
--
-- GL account attributes. What the client's own chart says about each account: its category, and whether it is an income or a balance line.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 7 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: company_name + local_account_no. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('gl_account_attributes', [
    'company_name',
    'local_account_no',
    'account_category',
    'income_balance',
    'debit_credit',
    'source_name',
    'note',
]) }}
