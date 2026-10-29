-- ============================================================================
-- check_tb_foots_lcy.sql — does every entity's trial balance foot to nil in
-- its own functional currency?
--
-- Control C-05. This is the SQL twin of soft check S1 in the intake app
-- (tb_intake/core/validators.check_s1_tb_foots), and it must stay in step with
-- it: same column, same grain, same tolerance.
--
-- WHICH COLUMN. `ledger_amount_local` is the one derived column the intake
-- schema carries — the pre-accrual ledger balance, debit-positive. It is the
-- right column because two source layouts cannot be summed naively: a row may
-- carry a blank `amount_local` with the figure only in the netted column, and
-- some tabs split debits and credits. Those rules live in
-- tb_intake/core/parser.derive_ledger_amount and nowhere else. Summing
-- `amount_local` instead will under-report, and summing
-- `amount_after_accruals_local` answers a different question (see query 6).
--
-- WHICH ROWS. Always read `v_tb_snapshot_active`, never `tb_snapshot`. The view
-- filters to uploads with status = 'active', so a superseded or soft-deleted
-- month drops out without anything being deleted. Querying the table directly
-- double-counts every month that has ever been replaced.
--
-- TOLERANCE is 1.00 in the entity's own currency, matching the app. Residuals
-- below that are rounding in the client's own pack.
-- ============================================================================


-- 1 ── THE HEADLINE. Every entity-period, with a verdict.
select
    to_char(s.period, 'YYYY-MM')                            as period,
    s.entity_code,
    min(s.currency)                                         as ccy,
    count(*)                                                as source_rows,
    round(sum(s.ledger_amount_local), 2)                    as residual_lcy,
    case when abs(sum(s.ledger_amount_local)) <= 1.00
         then 'OK' else 'CHECK' end                         as status
from intake.v_tb_snapshot_active s
group by s.period, s.entity_code
order by s.period, s.entity_code;


-- 2 ── BREAKS ONLY. The one to run routinely, and after every upload.
--      Returns no rows when everything foots.
select
    to_char(s.period, 'YYYY-MM')                            as period,
    s.entity_code,
    min(s.currency)                                         as ccy,
    round(sum(s.ledger_amount_local), 2)                    as residual_lcy
from intake.v_tb_snapshot_active s
group by s.period, s.entity_code
having abs(sum(s.ledger_amount_local)) > 1.00
order by abs(sum(s.ledger_amount_local)) desc;


-- 3 ── ONE-LINE PASS/FAIL for the whole warehouse.
select
    count(*)                                                        as entity_periods,
    count(*) filter (where abs(residual) <= 1.00)                   as footing,
    count(*) filter (where abs(residual) >  1.00)                   as not_footing,
    case when count(*) filter (where abs(residual) > 1.00) = 0
         then 'ALL ENTITY-PERIODS FOOT' else 'BREAKS PRESENT' end   as verdict
from (
    select entity_code, period, sum(ledger_amount_local) as residual
    from intake.v_tb_snapshot_active
    group by entity_code, period
) t;


-- 4 ── DRILL INTO A BREAK. What is driving one entity-period?
--      Largest absolute balances first; a single plug line stands out at the top.
--      Set the two literals before running.
select
    s.account_code_resolved,
    s.description,
    s.code_basis,
    round(s.ledger_amount_local, 2)                         as ledger_lcy,
    round(sum(s.ledger_amount_local) over (), 2)            as entity_residual_lcy
from intake.v_tb_snapshot_active s
where s.entity_code = 'MALAWI'               -- <<< set entity
  and s.period      = date '2026-07-31'      -- <<< set period (month END)
order by abs(s.ledger_amount_local) desc
limit 40;


-- 5 ── IS THE DATA YOU ARE READING THE DATA YOU THINK? One active upload per
--      period is enforced by a partial unique index, but confirm what is live
--      before quoting a figure — especially mid-replace.
select
    to_char(u.period, 'YYYY-MM')                            as period,
    u.status,
    u.source_filename,
    u.uploaded_by,
    u.uploaded_at,
    count(s.snapshot_id)                                    as rows_landed
from intake.tb_upload u
left join intake.tb_snapshot s on s.upload_id = u.upload_id
where u.status = 'active'
group by u.period, u.status, u.source_filename, u.uploaded_by, u.uploaded_at
order by u.period;


-- 6 ── A DIFFERENT QUESTION, worth asking separately: does the client's own
--      POST-accrual column foot? `ledger_amount_local` is pre-accrual (the BC
--      basis); the accrual overlay travels separately. Entities that carry no
--      accrual column return the same answer as query 1, so only ZAAC, ZARIB
--      and C&P are informative here. Nulls are excluded, not coalesced — an
--      empty cell and a zero are different facts in this schema.
select
    to_char(s.period, 'YYYY-MM')                            as period,
    s.entity_code,
    count(*) filter (where s.amount_after_accruals_local is not null)  as rows_with_netted,
    round(sum(s.amount_after_accruals_local), 2)            as residual_post_accrual_lcy
from intake.v_tb_snapshot_active s
group by s.period, s.entity_code
having count(*) filter (where s.amount_after_accruals_local is not null) > 0
order by s.period, s.entity_code;


-- 7 ── SAME CHECK, ONE LAYER UP. Against the dbt staging model rather than the
--      intake view, which is what the marts actually build on. The two must
--      agree; if they do not, something between the source and the model is
--      dropping or duplicating rows. Note the quoted PascalCase identifiers —
--      the model preserves BC naming and PostgreSQL folds unquoted ones.
select
    period,
    "Company_Name"                                          as entity_code,
    round(sum("Amount"), 2)                                 as residual_lcy,
    round(sum("Debit_Amount") - sum("Credit_Amount"), 2)    as residual_from_dr_cr,
    case when abs(sum("Amount")) <= 1.00 then 'OK' else 'CHECK' end as status
from staging.stg_tb_snapshot
group by period, "Company_Name"
order by period, "Company_Name";


-- ############################################################################
-- PART B — POST-MODELLING
--
-- Everything above asks whether what LANDED foots. Part B asks whether what the
-- model PRODUCES still balances, which is a different question with a different
-- right answer, for two reasons:
--
--   1. MAPPING DROPS ROWS. `fct_trial_balance` filters `statement_line_code is
--      not null`, so an unmapped account never reaches a statement. A residual
--      at that layer is therefore EXPECTED, and should equal the entity's net
--      unmapped amount — not nil. `rpt_subsidiary_tb` is the only mart that
--      keeps unmapped rows, which is what makes the bridge below possible.
--
--   2. SIGNS ARE NORMALISED. `int_sign_normalisation` multiplies by
--      `sign_multiplier`: SFP assets +1 and equity/liabilities -1, SCI expenses
--      +1 and income -1. The raw trial balance is debit-positive and sums to
--      nil; after normalisation assets AND liabilities are both positive, and
--      income AND expenses are both positive. So `sum(amount_local)` over
--      `fct_trial_balance` is MEANINGLESS as a balance test. The real tests are
--      B2 (assets = equity and liabilities) and B3 (SCI profit ties to the
--      net_profit row posted into equity).
--
-- Schemas are literal — `generate_schema_name` is overridden, so there is no
-- dbt_dev_ prefix. All amounts below are LCY (`amount_local`).
-- ############################################################################


-- B1 ── DID MODELLING LOSE ANYTHING? `rpt_subsidiary_tb` is account grain,
--       debit-positive, and KEEPS unmapped accounts, so it should still foot to
--       nil exactly as the intake view does. If query 1 foots and this does not,
--       the loss is between the source and the mart — a join fanning out or a
--       row dropped — and that is a model bug, not a data issue.
select
    period,
    company_name,
    min(functional_ccy)                                                     as ccy,
    count(*)                                                                as accounts,
    count(*) filter (where statement_line_code is null)                     as unmapped_accounts,
    round(sum(amount_local), 2)                                             as residual_lcy,
    round(sum(amount_local) filter (where statement_line_code is not null), 2) as mapped_lcy,
    round(sum(amount_local) filter (where statement_line_code is null), 2)  as unmapped_lcy,
    case when abs(sum(amount_local)) <= 1.00 then 'OK' else 'CHECK' end     as status
from subsidiary.rpt_subsidiary_tb
group by period, company_name
order by period, company_name;


-- B2 ── DOES THE SFP CLOSE? Assets against equity and liabilities, per entity
--       per period. Both sides are positive after sign normalisation, so the
--       test is a DIFFERENCE, not a sum.
--
--       `net_profit` is synthesised into equity by fct_trial_balance precisely
--       so this closes; the computed tax charge and the translation reserve plug
--       are unioned in for the same reason. A residual here should equal the
--       entity's net unmapped amount — B4 proves that rather than assuming it.
select
    period,
    company_name,
    round(sum(amount_local) filter (where category_l1 = 'ASSETS'), 2)                  as assets_lcy,
    round(sum(amount_local) filter (where category_l1 = 'EQUITY AND LIABILITIES'), 2)  as equity_and_liabs_lcy,
    round(  sum(amount_local) filter (where category_l1 = 'ASSETS')
          - sum(amount_local) filter (where category_l1 = 'EQUITY AND LIABILITIES'), 2) as sfp_residual_lcy,
    case when abs(  coalesce(sum(amount_local) filter (where category_l1 = 'ASSETS'), 0)
                  - coalesce(sum(amount_local) filter (where category_l1 = 'EQUITY AND LIABILITIES'), 0)) <= 1.00
         then 'CLOSES' else 'CHECK' end                                                as status
from core.fct_trial_balance
where statement_type = 'SFP'
group by period, company_name
order by period, company_name;


-- B3 ── DOES THE SCI RESULT REACH THE BALANCE SHEET? The profit the income
--       statement computes must equal the `net_profit` row fct_trial_balance
--       posts into equity. If these diverge, the SFP will still "close" while
--       carrying the wrong result — which is why this is a separate check.
with sci as (
    select
        period, company_name,
        sum(amount_local) filter (where category_l1 = 'INCOME')   as income_lcy,
        sum(amount_local) filter (where category_l1 = 'EXPENSES') as expenses_lcy
    from core.fct_trial_balance
    where statement_type = 'SCI'
    group by period, company_name
),
posted as (
    select period, company_name, sum(amount_local) as net_profit_posted_lcy
    from core.fct_trial_balance
    where statement_line_code = 'net_profit'
    group by period, company_name
)
select
    s.period,
    s.company_name,
    round(s.income_lcy, 2)                                                  as income_lcy,
    round(s.expenses_lcy, 2)                                                as expenses_lcy,
    round(s.income_lcy - s.expenses_lcy, 2)                                 as sci_result_lcy,
    round(coalesce(p.net_profit_posted_lcy, 0), 2)                          as net_profit_posted_lcy,
    round(abs(s.income_lcy - s.expenses_lcy) - abs(coalesce(p.net_profit_posted_lcy, 0)), 2)
                                                                            as magnitude_difference,
    case when abs(abs(s.income_lcy - s.expenses_lcy)
                  - abs(coalesce(p.net_profit_posted_lcy, 0))) <= 1.00
         then 'TIES' else 'CHECK' end                                       as status
from sci s
left join posted p on p.period = s.period and p.company_name = s.company_name
order by s.period, s.company_name;
--  Compared on MAGNITUDE because the equity row carries the opposite sign to the
--  income-statement result by construction. If you would rather see the signed
--  relationship, drop the abs() and read the two columns side by side once —
--  the sign is consistent across every entity-period, so establish it on one
--  row and then test signed thereafter.


-- B4 ── THE BRIDGE: is the post-model residual fully explained by what mapping
--       excluded? This is the query to keep. It ties the three layers together
--       and tells you whether a break is a DATA gap (unmapped) or a MODEL fault.
--
--       `magnitude_unexplained` near nil means the SFP residual is entirely the
--       unmapped accounts — expected, and closed by mapping them, not by code.
--       Anything else needs the model looked at.
with tb as (
    select period, company_name,
           sum(amount_local) filter (where statement_line_code is null) as unmapped_lcy,
           count(*) filter (where statement_line_code is null)          as unmapped_accounts,
           sum(amount_local)                                            as tb_residual_lcy
    from subsidiary.rpt_subsidiary_tb
    group by period, company_name
),
sfp as (
    select period, company_name,
             coalesce(sum(amount_local) filter (where category_l1 = 'ASSETS'), 0)
           - coalesce(sum(amount_local) filter (where category_l1 = 'EQUITY AND LIABILITIES'), 0)
             as sfp_residual_lcy
    from core.fct_trial_balance
    where statement_type = 'SFP'
    group by period, company_name
)
select
    t.period,
    t.company_name,
    round(t.tb_residual_lcy, 2)                                 as tb_residual_lcy,      -- expect ~0
    t.unmapped_accounts,
    round(coalesce(t.unmapped_lcy, 0), 2)                       as unmapped_lcy,
    round(coalesce(f.sfp_residual_lcy, 0), 2)                   as sfp_residual_lcy,
    round(abs(coalesce(f.sfp_residual_lcy, 0)) - abs(coalesce(t.unmapped_lcy, 0)), 2)
                                                                as magnitude_unexplained,
    case
        when abs(t.tb_residual_lcy) > 1.00                                  then 'TB ITSELF DOES NOT FOOT'
        when abs(abs(coalesce(f.sfp_residual_lcy,0))
                 - abs(coalesce(t.unmapped_lcy,0))) <= 1.00                 then 'EXPLAINED BY UNMAPPED'
        else 'INVESTIGATE — MODEL'
    end                                                         as verdict
from tb t
left join sfp f on f.period = t.period and f.company_name = t.company_name
order by abs(abs(coalesce(f.sfp_residual_lcy,0)) - abs(coalesce(t.unmapped_lcy,0))) desc;


-- B5 ── LAYER-BY-LAYER, one entity-period at a time. Run this when B4 says
--       INVESTIGATE: it shows where between the intake view and the mart the
--       number changed. Set the two literals.
select 'intake.v_tb_snapshot_active' as layer,
       round(sum(ledger_amount_local), 2) as residual_lcy, count(*) as rows_
from intake.v_tb_snapshot_active
where entity_code = 'MALAWI' and period = date '2026-07-31'
union all
select 'staging.stg_tb_snapshot',
       round(sum("Amount"), 2), count(*)
from staging.stg_tb_snapshot
where "Company_Name" = 'MALAWI' and period = '2026-07'
union all
select 'subsidiary.rpt_subsidiary_tb (all)',
       round(sum(amount_local), 2), count(*)
from subsidiary.rpt_subsidiary_tb
where company_name = 'MALAWI' and period = '2026-07'
union all
select 'subsidiary.rpt_subsidiary_tb (mapped only)',
       round(sum(amount_local), 2), count(*)
from subsidiary.rpt_subsidiary_tb
where company_name = 'MALAWI' and period = '2026-07'
  and statement_line_code is not null;
--  Note the period literals differ by layer: `intake` stores a DATE month-end,
--  the staging model and the marts carry a 'YYYY-MM' STRING. That is not a bug
--  to fix here — it is the shape each layer actually has.
