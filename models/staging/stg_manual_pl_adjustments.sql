{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_manual_pl_adjustments
--
-- Manual P&L adjustments. Adjustments posted below profit before tax in the Group report — exceptional items and the like.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 6 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: period + report_line_code + entity_scope + adjustment_type. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('manual_pl_adjustments', [
    'period',
    'report_line_code',
    'entity_scope',
    'adjustment_type',
    'amount_kes',
    'notes',
]) }}
