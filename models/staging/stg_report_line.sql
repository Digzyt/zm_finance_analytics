{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_report_line
--
-- Report lines. The lines of the Group report, which is presented by entity rather than by statement line.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 5 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: report_line_code. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('report_line', [
    'report_line_code',
    'section',
    'presentation_sign',
    'line_order',
    'line_label',
]) }}
