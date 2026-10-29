{{ config(materialized='view', tags=['staging', 'mapping']) }}

-- =============================================================================
-- stg_account_map
--
-- The effective-dated (entity, account) -> statement line mapping, behind one
-- contract so every downstream model is identical on both routes.
--
--   intake  intake.account_map, written by the tb_intake app. THE SOURCE OF
--           TRUTH since 28 October 2026. Soft-deleted rows are filtered here,
--           so a delete in the app removes the mapping from the model without
--           removing its history from the database.
--   seed    seeds/reference/account_map.csv, the historical snapshot. Kept so
--           `--vars 'account_map_source: seed'` reproduces the old build
--           exactly, which is how the cutover was proven.
--
-- Exactly the seed's five columns, in the seed's names: nothing downstream
-- should care which route ran.
-- =============================================================================

{% if var('account_map_source', 'intake') == 'intake' %}

select
    company_name,
    local_account_no,
    statement_line_code,
    cast(effective_from as date) as effective_from,
    cast(effective_to   as date) as effective_to
from {{ source('intake', 'account_map') }}
where deleted_at is null

{% else %}

select
    company_name,
    local_account_no,
    statement_line_code,
    cast(effective_from as date) as effective_from,
    cast(effective_to   as date) as effective_to
from {{ ref('account_map') }}

{% endif %}
