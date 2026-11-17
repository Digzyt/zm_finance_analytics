{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_tax_rate
--
-- Tax rates. The effective rate applied to each entity's profit before tax, by month.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 6 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: company_name + period. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('tax_rate', [
    'company_name',
    'period',
    'tax_rate',
    'basis',
    'source',
    'notes',
]) }}
