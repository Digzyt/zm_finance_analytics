{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_statement_line
--
-- Statement lines. The canonical SCI and SFP line catalogue every mapped account rolls up to.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 9 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: statement_line_code. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('statement_line', [
    'statement_line_code',
    'statement_type',
    'sign_multiplier',
    'line_order',
    'category_l1',
    'category_l2',
    'category_l3',
    'line_label',
    'tb_category',
]) }}
