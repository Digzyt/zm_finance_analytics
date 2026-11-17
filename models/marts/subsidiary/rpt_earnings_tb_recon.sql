{{
  config(
    materialized = 'table',
    tags = ['marts', 'subsidiary', 'earnings', 'report']
  )
}}

-- =============================================================================
-- rpt_earnings_tb_recon — the Earnings Listing against the trial balance, by
-- entity, revenue line and month. Control C-34 tests it at entity-month.
--
-- Compared in LOCAL currency, so a difference is never an FX effect. The TB's
-- income is year to date, so a month's TB figure is that month's YTD less the
-- prior month's. A line missing from a month's TB counts as zero: its balance has
-- been reversed or reclassified, so carrying it forward would count it twice.
--
-- A gap here is reported, never adjusted: neither side is changed to make them
-- agree. The usual causes are timing (the listing dates by invoice, the TB by
-- posting), figures the listing only gives year to date, and lines classified
-- differently. listing_ytd_only_local sits in the as-at period, so it reaches
-- the YTD comparison but not the month one.
-- =============================================================================

with listing as (
    select
        company_name,
        revenue_line                                                   as statement_line_code,
        period,
        max(currency)                                                  as currency,
        sum(case when period_basis = 'month' then amount_local else 0 end) as month_local,
        sum(case when period_basis = 'ytd'   then amount_local else 0 end) as ytd_only_local
    from {{ ref('stg_earnings_listing') }}
    group by company_name, revenue_line, period
),

periods as (
    select distinct period from listing
),

currencies as (
    select company_name, max(currency) as currency from listing group by company_name
),

tb as (
    select
        company_name,
        statement_line_code,
        period,
        sum(amount_local)                                              as ytd_local
    from {{ ref('rpt_subsidiary_sci') }}
    where category_l1 = 'INCOME'
      and company_name in (select company_name from currencies)
      and period in (select period from periods)
    group by company_name, statement_line_code, period
),

keys as (
    select company_name, statement_line_code from listing
    union
    select company_name, statement_line_code from tb
),

filled as (
    select
        k.company_name,
        k.statement_line_code,
        p.period,
        coalesce(l.month_local, 0)                                     as listing_month_local,
        coalesce(l.ytd_only_local, 0)                                  as listing_ytd_only_local,
        coalesce(t.ytd_local, 0)                                       as tb_ytd_local
    from keys k
    cross join periods p
    left join listing l
           on l.company_name = k.company_name
          and l.statement_line_code = k.statement_line_code
          and l.period = p.period
    left join tb t
           on t.company_name = k.company_name
          and t.statement_line_code = k.statement_line_code
          and t.period = p.period
),

moved as (
    select
        f.*,
        tb_ytd_local - lag(tb_ytd_local, 1, cast(0 as numeric)) over (
            partition by company_name, statement_line_code, left(period, 4)
            order by period
        )                                                              as tb_month_local,
        sum(listing_month_local + listing_ytd_only_local) over (
            partition by company_name, statement_line_code, left(period, 4)
            order by period
        )                                                              as listing_ytd_local
    from filled f
)

select
    m.company_name,
    e.entity_name,
    e.consolidation_method,
    c.currency,
    m.statement_line_code,
    d.line_label,
    m.period,

    cast(m.listing_month_local    as numeric(20, 4))                   as listing_month_local,
    cast(m.tb_month_local         as numeric(20, 4))                   as tb_month_local,
    cast(m.listing_month_local - m.tb_month_local as numeric(20, 4))   as month_diff_local,

    cast(m.listing_ytd_only_local as numeric(20, 4))                   as listing_ytd_only_local,
    cast(m.listing_ytd_local      as numeric(20, 4))                   as listing_ytd_local,
    cast(m.tb_ytd_local           as numeric(20, 4))                   as tb_ytd_local,
    cast(m.listing_ytd_local - m.tb_ytd_local as numeric(20, 4))       as ytd_diff_local,

    f.rate_to_kes                                                      as fx_rate_average,
    cast((m.listing_ytd_local - m.tb_ytd_local) * f.rate_to_kes as numeric(20, 4)) as ytd_diff_kes

from moved m
left join currencies c
       on c.company_name = m.company_name
left join {{ ref('dim_entity') }} e
       on e.entity_code = m.company_name
left join {{ ref('dim_statement_line') }} d
       on d.statement_line_code = m.statement_line_code
left join {{ ref('stg_fx_rate') }} f
       on f.currency  = c.currency
      and f.period    = m.period
      and f.rate_type = 'AVERAGE'
