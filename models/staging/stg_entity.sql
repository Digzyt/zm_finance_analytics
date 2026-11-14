{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_entity
--
-- Entity register. Who is in the group, in what currency, and how each one consolidates.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 7 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: entity_code. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('entity', [
    'entity_code',
    'entity_name',
    'functional_ccy',
    'consolidation_method',
    'parent_entity_code',
    'is_active',
    'region',
]) }}
