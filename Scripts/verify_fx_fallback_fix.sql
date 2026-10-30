-- verify_fx_fallback_fix.sql — run AFTER a full `dbt build`.
--
-- NOT after a narrow selector. On PostgreSQL, `dbt seed --full-refresh` issues
-- `drop table if exists ... cascade`, so refreshing the account_map seed drops
-- every view built on it -- int_account_mapping, int_sign_normalisation,
-- int_fx_translation and the rest of the chain. A narrow build afterwards does
-- not recreate them and fails with "relation ... does not exist".
-- `dbt build --select account_map+` is the exact blast radius; a plain
-- `dbt build` is 29 models in ~25s and is the safer habit.
-- Confirms the unmapped-account FX fallback is applied and nothing else moved.

-- 1 ── No unmapped foreign-currency row should still sit at rate 1.0.
--      Expect ZERO rows. Before the fix this returned 2 Malawi, 13 MENA,
--      10-11 Nigeria, 4-5 Rwanda and 2 ZATL rows per month.
select period, company_name, functional_ccy, count(*) as rows_still_untranslated
from subsidiary.rpt_subsidiary_tb
where statement_line_code is null
  and functional_ccy <> 'KES'
  and coalesce(fx_rate_applied, 1) = 1
group by 1,2,3
order by 1,2;

-- 2 ── What the fallback is now carrying, per entity-period. PACK_KES_UNMAPPED
--      rows use the client's own KES figure; CLOSING_UNMAPPED_FALLBACK rows are
--      the ones whose pack had none, and are the only ones still on a guess.
select period, company_name, functional_ccy, fx_rate_basis,
       count(*) as accounts,
       round(sum(amount_local)::numeric, 2) as amount_lcy,
       round(sum(amount_kes)::numeric, 2)   as amount_kes,
       round(min(fx_rate_applied)::numeric, 7) as rate_applied
from subsidiary.rpt_subsidiary_tb
where fx_rate_basis in ('PACK_KES_UNMAPPED', 'CLOSING_UNMAPPED_FALLBACK')
group by 1,2,3,4
order by 1,2;

-- 3 ── The TB must still foot in LCY. The fix touches only the KES column;
--      if anything here moves, the change did more than intended.
select period, company_name,
       round(sum(amount_local)::numeric, 2) as residual_lcy,
       case when abs(sum(amount_local)) <= 1.00 then 'OK' else 'CHECK' end as status
from subsidiary.rpt_subsidiary_tb
group by 1,2
having abs(sum(amount_local)) > 1.00
order by 1,2;

-- 4 ── Mapped rows must be untouched. Every mapped row should report CLOSING,
--      AVERAGE or KES_PARITY — never the fallback.
select fx_rate_basis, count(*) as rows_
from subsidiary.rpt_subsidiary_tb
where statement_line_code is not null
group by 1 order by 2 desc;


-- ============================================================================
-- ACCRUAL OVERLAY — now sourced from intake (28 Oct 2026)
-- stg_tb_accrual reads intake.v_tb_snapshot_active on the `intake` route, so a
-- month that is uploaded is a month whose accruals are present. These confirm it.
-- ============================================================================

-- 5 ── The overlay must now reach July, August and September. Before the switch
--      it stopped at June. Expect ZAAC, ZARIB and C&P only.
select period, company_name, count(*) as accounts,
       round(sum(accrual_local)::numeric, 2)      as net_accrual_lcy,   -- ~0: a reclassification
       round(sum(abs(accrual_local))::numeric, 2) as gross_accrual_lcy
from staging.stg_tb_accrual
group by 1,2
order by 1,2;

-- 6 ── bronze + overlay = the client's reported figure, by construction.
--      amount_after_accruals_local must equal amount_local + accruals_local on
--      every row of the TB mart. Expect ZERO rows.
select period, company_name, local_account_no, description,
       round(amount_local::numeric, 2)                as amount_local,
       round(accruals_local::numeric, 2)              as accruals_local,
       round(amount_after_accruals_local::numeric, 2) as after_accruals,
       round((amount_after_accruals_local - amount_local - accruals_local)::numeric, 2) as broken_by
from subsidiary.rpt_subsidiary_tb
where abs(amount_after_accruals_local - amount_local - accruals_local) > 0.01
order by abs(amount_after_accruals_local - amount_local - accruals_local) desc;

-- 7 ── The TB must still foot in LCY after the overlay change. The overlay is a
--      reclassification, so it cannot move the footing. Expect ZERO rows.
select period, company_name,
       round(sum(amount_after_accruals_local)::numeric, 2) as residual_post_accrual_lcy
from subsidiary.rpt_subsidiary_tb
group by 1,2
having abs(sum(amount_after_accruals_local)) > 1.00
order by 1,2;
