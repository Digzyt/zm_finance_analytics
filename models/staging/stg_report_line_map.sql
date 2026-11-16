{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_report_line_map
--
-- Report line map. Which Group report line each local account rolls up to — the account map's opposite number for the Group report.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 3 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: company_name + local_account_no. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('report_line_map', [
    'company_name',
    'local_account_no',
    'report_line_code',
]) }}
