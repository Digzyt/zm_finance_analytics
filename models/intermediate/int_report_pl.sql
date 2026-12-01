{{
  config(
    materialized = 'view',
    tags = ['intermediate', 'management_reporting']
  )
}}

-- =============================================================================
-- int_report_pl — management P&L layer for the "Zamara Group Financial Report".
--
-- Re-pivots the SCI side of int_tb_with_accruals from IFRS statement lines into
-- the management taxonomy used by the monthly Group/CEO pack: revenue at entity
-- grain (Kenyan entities as single revenue lines; ZAMRE / Zarinet / MENA as
-- single net lines) and expenses by NATURE (Personnel, Travelling, Premises...).
--
-- Each account reaches its report line through its STATEMENT LINE, by the
-- rule in seeds/reference/report_line_rule.csv (entity x statement line ->
-- report line): income by entity (the five Zarinet entities together); ZAMRE,
-- MENA and Zarinet expenses as one line each; the Kenyan entities' expenses by
-- nature. Taxation has no rule: the management P&L stops at profit before tax.
-- The line taxonomy + presentation sign live in the report_line seed.
-- This is additive: it does not touch the IFRS rpt_consolidated_* marts.
--
-- Until December 2026 this read a per-account map (report_line_map) and the
-- TB BEFORE accruals. The map was maintained by hand and fell behind: in
-- October 2026 it missed 1.87bn of income and 678m of expenses, and some of its
-- rows were shifted a line (telephone under Advertising). Deriving the line from
-- the statement line means a new account reaches the Group P&L as soon as it is
-- mapped, and the totals agree with Finance's own group figures by nature.
-- Control C-25 fails if an income-statement account has no rule.
--
-- amount_kes from int_tb_with_accruals is sign-normalised (income & expense both
-- positive) and includes the client's accrual overlay, as the subsidiary
-- statements do. presentation_sign flips expenses negative for P&L presentation.
-- period flows from stg_* (now a real dimension): every period appears in the mart.
-- =============================================================================

with tb as (
    select * from {{ ref('int_tb_with_accruals') }}
    where statement_type = 'SCI'
),

map as (
    select * from {{ ref('report_line_rule') }}
),

rl as (
    select * from {{ ref('stg_report_line') }}
),

-- TB-derived report-line amounts (presentation-signed)
tb_lines as (
    select
        tb.period,
        map.report_line_code,
        sum(tb.amount_kes * cast(rl.presentation_sign as int)) as amount_kes
    from tb
    join map
      on map.company_name        = tb.company_name
     and map.statement_line_code = tb.statement_line_code
    join rl
      on rl.report_line_code  = map.report_line_code
    group by tb.period, map.report_line_code
),

-- Manual P&L adjustments NOT in the TB (e.g. Exceptional Items). Amounts are
-- already in report presentation terms (positive = increases profit).
manual as (
    select
        period,
        report_line_code,
        sum(cast(amount_kes as numeric(20,4))) as amount_kes
    from {{ ref('stg_manual_pl_adjustments') }}
    group by period, report_line_code
),

combined as (
    select period, report_line_code, amount_kes from tb_lines
    union all
    select period, report_line_code, amount_kes from manual
)

select
    c.period,
    c.report_line_code,
    rl.section,
    rl.line_order,
    rl.line_label,
    sum(c.amount_kes) as amount_actual_kes
from combined c
join rl on rl.report_line_code = c.report_line_code
group by c.period, c.report_line_code, rl.section, rl.line_order, rl.line_label
