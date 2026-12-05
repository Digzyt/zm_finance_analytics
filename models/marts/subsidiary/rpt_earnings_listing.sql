{{
  config(
    materialized = 'table',
    tags = ['marts', 'subsidiary', 'earnings', 'report']
  )
}}

-- =============================================================================
-- rpt_earnings_listing — the group Earnings Listing, final for Power BI.
--
-- Revenue by client, department and sector, one row per listing line and month.
-- A separate dataset from the trial balance: nothing in the statements reads it,
-- and it is onboarded on its own until Finance decides how far to integrate it.
--
-- Basis: functional currency as the listing states it, plus KES at the
-- year-to-date average rate at the listing's as-at period (fx_rate, AVERAGE, the
-- latest period in the seed). That is the rate the listing's own KES figures
-- use, so entity totals agree to them; every month is therefore at the one rate.
--
-- period_basis 'ytd' marks figures the listing only states year to date. They
-- sit in the as-at period, so filter to 'month' for a monthly trend.
-- =============================================================================

with src as (
    select * from {{ ref('stg_earnings_listing') }}
),

as_at as (
    select max(period) as period from src
)

select
    s.period,
    s.period_basis,
    a.period                                                     as as_at_period,

    s.company_name,
    e.entity_name,
    e.region,
    e.consolidation_method,

    s.revenue_line,
    l.line_label,
    s.department,
    s.division,
    s.sector,

    s.client_name,
    s.customer_type,
    s.business_type,
    s.insurer_name,
    s.class_of_business,
    s.description,
    s.document_ref,

    s.currency,
    s.premium_local,
    s.amount_local,
    f.rate_to_kes                                                as fx_rate_average,
    cast(s.premium_local * f.rate_to_kes as numeric(20, 4))      as premium_kes,
    cast(s.amount_local  * f.rate_to_kes as numeric(20, 4))      as amount_kes,

    s.source_sheet,
    s.source_row

from src s
cross join as_at a
left join {{ ref('dim_entity') }} e
       on e.entity_code = s.company_name
left join {{ ref('dim_statement_line') }} l
       on l.statement_line_code = s.revenue_line
left join {{ ref('stg_fx_rate') }} f
       on f.currency  = s.currency
      and f.period    = a.period
      and f.rate_type = 'AVERAGE'
