{{ config(materialized='view', tags=['staging', 'reference', 'legacy']) }}

-- =============================================================================
-- stg_prior_year
--
-- Last year's year-to-date actual by Group P&L report line and month (LYTD),
-- as the client states it in the LYMTD columns of the Budget and LYTD Comparison
-- workbook. Written by Scripts/extract_budget.py --prior-year with the same
-- parser, label mapping and self-tests as the budget, and on the same basis as
-- `stg_budget`: income positive, expenses negative.
--
-- A one-off legacy load for 2026 (Karithi, 23 Nov 2026). The warehouse holds no
-- 2025 actuals, so the client's comparative is the only source of a prior year.
-- It is a frozen snapshot nobody edits, which is why it is a repository seed
-- rather than an app-owned reference table. From 2027 prior year should be
-- derived from our own published 2026 actuals (fct_trial_balance at period minus
-- twelve months) and this seed retired.
--
-- Natural key: report_line_code + period.
-- =============================================================================

select
    cast(report_line_code as {{ dbt.type_string() }})          as report_line_code,
    cast(period as {{ dbt.type_string() }})                    as period,
    cast(amount_prior_year_kes as {{ dbt.type_numeric() }})    as amount_prior_year_kes
from {{ ref('prior_year') }}
