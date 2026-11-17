{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_fx_rate
--
-- FX rates. Closing and average rates to KES by currency and month. Closing is applied to the SFP, average to the SCI, matching how the client uses their own Rates tab.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 5 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: currency + period + rate_type. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('fx_rate', [
    'currency',
    'period',
    'rate_type',
    'rate_to_kes',
    'rate_source',
]) }}
