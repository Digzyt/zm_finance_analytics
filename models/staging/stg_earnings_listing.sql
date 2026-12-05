{{
  config(
    materialized = 'view',
    tags = ['staging', 'earnings']
  )
}}

-- =============================================================================
-- stg_earnings_listing — the group Earnings Listing, normalised.
--
-- Reads the earnings_listing reference seed (one row per listing line and month,
-- in each entity's FUNCTIONAL currency, income positive) and casts every column
-- to a stable type. Line grain: a client can appear many times in a month.
--
-- A separate dataset from the trial balance. It restates the year to date on
-- each load, so nothing here accumulates.
-- =============================================================================

select
    cast(period            as {{ dbt.type_string() }}) as period,
    cast(period_basis      as {{ dbt.type_string() }}) as period_basis,
    cast(company_name      as {{ dbt.type_string() }}) as company_name,
    cast(revenue_line      as {{ dbt.type_string() }}) as revenue_line,
    cast(department        as {{ dbt.type_string() }}) as department,
    cast(division          as {{ dbt.type_string() }}) as division,
    cast(sector            as {{ dbt.type_string() }}) as sector,
    cast(client_name       as {{ dbt.type_string() }}) as client_name,
    cast(customer_type     as {{ dbt.type_string() }}) as customer_type,
    cast(business_type     as {{ dbt.type_string() }}) as business_type,
    cast(insurer_name      as {{ dbt.type_string() }}) as insurer_name,
    cast(class_of_business as {{ dbt.type_string() }}) as class_of_business,
    cast(description       as {{ dbt.type_string() }}) as description,
    cast(document_ref      as {{ dbt.type_string() }}) as document_ref,
    cast(currency          as {{ dbt.type_string() }}) as currency,
    cast(premium_local     as numeric(20, 4))          as premium_local,
    cast(amount_local      as numeric(20, 4))          as amount_local,
    cast(source_sheet      as {{ dbt.type_string() }}) as source_sheet,
    cast(source_row        as integer)                 as source_row
from {{ ref('earnings_listing') }}
