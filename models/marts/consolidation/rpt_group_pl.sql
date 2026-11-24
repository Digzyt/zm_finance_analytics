{{
  config(
    materialized = 'table',
    tags = ['marts', 'consolidation', 'report', 'management_reporting']
  )
}}

-- =============================================================================
-- rpt_group_pl — "Zamara Group Financial Report" management P&L (the "Group"
-- sheet of the monthly CEO pack). One row per report line for the reporting
-- period, with Actual / Budget / Variance and a Prior-Year placeholder.
--
-- Columns mirror the workbook:
--   amount_actual_gross_kes  - Actual before bad-debt provision (= Actual today)
--   bad_debt_provision_kes   - from bad_debt_provision seed (Debtor Analysis); reduces revenue
--   amount_actual_net_kes    - Actual gross less bad-debt provision (matches workbook Net)
--   amount_budget_kes        - from the budget seed (Jan-Jun 2026 all loaded)
--   variance_kes / _pct      - Actual(Net) vs Budget
--   amount_prior_year_kes    - last year's YTD actual, from the client's LYMTD columns
--                              (stg_prior_year); a one-off legacy load for 2026
--
-- Reconciliation status (as at 2026-04, see handover): Kenyan expense-by-nature
-- and ZAMRE tie to the workbook; ZARIB/ZAAC revenue (gross-vs-net definition),
-- MENA (balance-sheet-heavy provisional mapping) and Zarinet (unmapped accounts)
-- carry documented variances pending the Finance account-map review.
-- =============================================================================

with rl as (
    select * from {{ ref('stg_report_line') }}
),

actual as (
    select * from {{ ref('int_report_pl') }}
),

bud as (
    select * from {{ ref('stg_budget') }}
),

py as (
    select * from {{ ref('stg_prior_year') }}
),

prov as (
    select * from {{ ref('int_bad_debt_provision') }}
),

periods as (
    select distinct period from actual
)

select
    p.period,
    rl.report_line_code,
    rl.section,
    rl.line_order,
    rl.line_label,

    coalesce(a.amount_actual_kes, 0)                       as amount_actual_gross_kes,
    -- provision reduces revenue (stored negative); NULL on non-revenue lines
    case when pr.provision_kes is not null
         then -pr.provision_kes else cast(null as {{ dbt.type_numeric() }})
    end                                                    as bad_debt_provision_kes,
    coalesce(a.amount_actual_kes, 0) - coalesce(pr.provision_kes, 0) as amount_actual_net_kes,

    b.amount_budget_kes                                    as amount_budget_kes,
    (coalesce(a.amount_actual_kes,0) - coalesce(pr.provision_kes,0)) - coalesce(b.amount_budget_kes, 0) as variance_kes,
    {{ zamara_finance.safe_divide(
         '(coalesce(a.amount_actual_kes,0) - coalesce(pr.provision_kes,0)) - coalesce(b.amount_budget_kes,0)',
         'b.amount_budget_kes') }}                         as variance_pct,

    -- Prior year: last year's YTD actual for the same period, as the client states
    -- it in the LYMTD columns of the Budget and LYTD Comparison workbook, on the
    -- same basis as the budget (income positive, expenses negative).
    --
    -- A one-off legacy load for 2026 (Karithi, 23 Nov 2026): the warehouse holds
    -- no 2025 actuals, so the client's comparative is the only source. It is
    -- their figure, not ours, and the recon has found defects in their statements
    -- before, so read it as the client's prior year. From 2027 prior year should be
    -- DERIVED from fct_trial_balance at period minus twelve months, so it equals
    -- the actual we published a year earlier, and stg_prior_year retired.
    -- NULL where the workbook gives no prior year for the line.
    py.amount_prior_year_kes                               as amount_prior_year_kes

from periods p
cross join rl
left join actual a
       on a.report_line_code = rl.report_line_code
      and a.period           = p.period
left join bud b
       on b.report_line_code = rl.report_line_code
      and b.period           = p.period
left join prov pr
       on pr.report_line_code = rl.report_line_code
      and pr.period           = p.period
left join py
       on py.report_line_code = rl.report_line_code
      and py.period           = p.period
order by p.period, rl.line_order
