{{ config(materialized='view', tags=['staging', 'reference', 'legacy']) }}

-- =============================================================================
-- stg_prior_year_subsidiary
--
-- Last year's year-to-date actual by entity, statement line and month (LYTD),
-- from the LYMTD columns of the client's Budget and LYTD Comparison workbook
-- (Scripts/extract_budget.py --prior-year). Same grain and the same basis as
-- `stg_budget_subsidiary`: presentation sign, so income AND expenses are
-- positive, matching rpt_subsidiary_sci's actuals. Self-tested to roll up to
-- `stg_prior_year` exactly.
--
-- A one-off legacy load for 2026; see stg_prior_year for why it is a seed and
-- when it should be retired.
--
-- Natural key: company_name + statement_line_code + period.
-- =============================================================================

select
    cast(company_name as {{ dbt.type_string() }})              as company_name,
    cast(statement_line_code as {{ dbt.type_string() }})       as statement_line_code,
    cast(period as {{ dbt.type_string() }})                    as period,
    cast(amount_prior_year_kes as {{ dbt.type_numeric() }})    as amount_prior_year_kes
from {{ ref('prior_year_subsidiary') }}
