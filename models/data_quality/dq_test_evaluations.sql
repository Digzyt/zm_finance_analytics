{{
  config(
    materialized = 'table',
    tags = ['data_quality', 'dq']
  )
}}

-- =============================================================================
-- dq_test_evaluations — the atomic pass/fail rows for every AUTOMATED (in-warehouse)
-- data-quality control, one row per evaluated unit.
--
-- This is the base table behind the Power BI Data Quality page. It is aggregated
-- into dq_test_results (the summary the page shows: tests, records tested, passed,
-- failed) and filtered into dq_test_failures (the drill-through detail).
--
-- test_id maps 1:1 to the Reconciliation Control Matrix (governance pack sheet 11),
-- so a row here is "control C-nn, evaluated for this unit, in this period".
-- Controls whose evidence is produced outside the warehouse (the reseed / recon
-- scripts, or a manual attestation) are NOT here — they are carried in the
-- dq_external_results seed and unioned in dq_test_results.
--
-- Uniform schema every CTE conforms to:
--   test_id · period · unit_type · unit_key · entity · description
--   · metric_value · threshold · passed (bool) · fail_reason
--
-- Portability note (DISCIPLINES): concatenation goes through dbt.concat, which
-- renders `||` on Postgres and concat() on Fabric; booleans go through
-- zamara_finance.bool_col / bool_expr, because T-SQL has no boolean type and
-- `passed` lands there as BIT. Read `passed` with is_true / is_false, never
-- bare. Note concat() treats NULL as '', where `||` yields NULL: where that
-- difference mattered (C-32, C-33) the intent is spelled out with CASE.
-- =============================================================================

with

-- ---- C-05  Entity trial balance foots in functional currency ----------------
c05 as (
    select
        cast('C-05' as {{ dbt.type_string() }})                                    as test_id,
        period,
        cast('entity-period' as {{ dbt.type_string() }})                           as unit_type,
        cast({{ dbt.concat(["\"Company_Name\"", "' '", "period"]) }} as {{ dbt.type_string() }})           as unit_key,
        cast("Company_Name" as {{ dbt.type_string() }})                            as entity,
        cast('Trial balance foots (debit = credit)' as {{ dbt.type_string() }})    as description,
        cast(round(sum(coalesce(cast("Debit_Amount"  as numeric(20,4)), 0)
                     - coalesce(cast("Credit_Amount" as numeric(20,4)), 0)), 4)
             as numeric(20,4))                                                      as metric_value,
        cast(1.0 as numeric(20,4))                                                 as threshold,
        {% call zamara_finance.bool_col() %}abs(sum(coalesce(cast("Debit_Amount"  as numeric(20,4)), 0)
              - coalesce(cast("Credit_Amount" as numeric(20,4)), 0))) <= 1.0{% endcall %}        as passed,
        case when abs(sum(coalesce(cast("Debit_Amount" as numeric(20,4)), 0)
                       - coalesce(cast("Credit_Amount" as numeric(20,4)), 0))) > 1.0
             then {{ dbt.concat(["'Trial balance does not foot: net '", "round(sum(coalesce(cast(\"Debit_Amount\"  as numeric(20,4)), 0)
                             - coalesce(cast(\"Credit_Amount\" as numeric(20,4)), 0)), 2)", "' in functional currency'"]) }}
             else null end                                                         as fail_reason
    -- Follows the tb_source var: both routes expose Debit_Amount and
    -- Credit_Amount, so the footing expression above is unchanged.
    from {% if var('tb_source', 'seed') == 'intake' %}{{ ref('stg_tb_snapshot') }}{% else %}{{ ref('stg_gl_entry') }}{% endif %}
    group by "Company_Name", period
),

-- ---- (shared) latest reporting period -----------------------------------------
latest_period as (select max(period) as p from {{ ref('rpt_subsidiary_tb') }}),

-- ---- C-08  Accrual overlay nets to nil within an entity-period ---------------
c08 as (
    select
        cast('C-08' as {{ dbt.type_string() }})                                    as test_id,
        period,
        cast('entity-period' as {{ dbt.type_string() }})                           as unit_type,
        cast({{ dbt.concat(["company_name", "' '", "period"]) }} as {{ dbt.type_string() }})             as unit_key,
        cast(company_name as {{ dbt.type_string() }})                              as entity,
        cast('Accrual overlay nets to nil' as {{ dbt.type_string() }})             as description,
        cast(round(sum(cast(accrual_local as numeric(20,4))), 4) as numeric(20,4))                        as metric_value,
        cast(1.0 as numeric(20,4))                                                 as threshold,
        {% call zamara_finance.bool_col() %}abs(sum(cast(accrual_local as numeric(20,4)))) <= 1.0{% endcall %}                                             as passed,
        case when abs(sum(cast(accrual_local as numeric(20,4)))) > 1.0
             then {{ dbt.concat(["'Accrual overlay does not net to nil: '", "round(sum(cast(accrual_local as numeric(20,4))), 2)"]) }}
             else null end                                                         as fail_reason
    -- The overlay the model actually applies, on whichever tb_source route ran.
    -- This read the tb_accrual seed directly, so once the overlay moved to intake
    -- it went on testing a file the model no longer used -- which is how three
    -- months of missing accruals produced no failure here.
    from {{ ref('stg_tb_accrual') }}
    group by company_name, period
),

-- ---- C-11  Elimination journals balance (debit = credit) --------------------
c11 as (
    select
        cast('C-11' as {{ dbt.type_string() }})                                    as test_id,
        period,
        cast('journal' as {{ dbt.type_string() }})                                 as unit_type,
        cast({{ dbt.concat(["journal_id", "'|'", "period"]) }} as {{ dbt.type_string() }})               as unit_key,
        cast(max(entity_scope) as {{ dbt.type_string() }})                         as entity,
        cast(max(journal_description) as {{ dbt.type_string() }})                  as description,
        cast(round(sum(coalesce(cast(debit_kes  as numeric(20,4)), 0)
                     - coalesce(cast(credit_kes as numeric(20,4)), 0)), 4)
             as numeric(20,4))                                                      as metric_value,
        cast(0.005 as numeric(20,4))                                               as threshold,
        {% call zamara_finance.bool_col() %}abs(sum(coalesce(cast(debit_kes  as numeric(20,4)), 0)
              - coalesce(cast(credit_kes as numeric(20,4)), 0))) <= 0.005{% endcall %}          as passed,
        case when abs(sum(coalesce(cast(debit_kes  as numeric(20,4)), 0)
                       - coalesce(cast(credit_kes as numeric(20,4)), 0))) > 0.005
             then {{ dbt.concat(["'Journal out of balance by KES '", "round(sum(coalesce(cast(debit_kes  as numeric(20,4)), 0)
                             - coalesce(cast(credit_kes as numeric(20,4)), 0)), 2)"]) }}
             else null end                                                         as fail_reason
    from {{ ref('stg_elimination_journal') }}
    group by journal_id, period
),

-- ---- C-12  Budget: subsidiary grain rolls up to group grain (income lines) ---
group_income as (
    select period, report_line_code,
           sum(cast(amount_budget_kes as numeric(20,4))) as group_kes
    from {{ ref('stg_budget') }}
    where report_line_code in ('zaac_revenue','cp_revenue','zarib_revenue',
                               'zhl_interest','zamre_revenue','mena_revenue')
    group by period, report_line_code
),
entity_of as (
    select cast('zaac_revenue'  as {{ dbt.type_string() }}) as report_line_code,
           cast('ZAAC'          as {{ dbt.type_string() }}) as company_name
    union all select 'cp_revenue',    'C&P'
    union all select 'zarib_revenue', 'ZARIB'
    union all select 'zhl_interest',  'ZHL'
    union all select 'zamre_revenue', 'ZAMRE'
    union all select 'mena_revenue',  'MENA'
),
sub_income as (
    select b.period, e.report_line_code,
           sum(cast(b.amount_budget_kes as numeric(20,4))) as sub_kes
    from {{ ref('stg_budget_subsidiary') }} b
    join {{ ref('stg_statement_line') }} sl on sl.statement_line_code = b.statement_line_code
    join entity_of e on e.company_name = b.company_name
    where sl.category_l1 = 'INCOME'
    group by b.period, e.report_line_code
),
c12 as (
    select
        cast('C-12' as {{ dbt.type_string() }})                                    as test_id,
        g.period,
        cast('report-line-period' as {{ dbt.type_string() }})                      as unit_type,
        cast({{ dbt.concat(["g.report_line_code", "'|'", "g.period"]) }} as {{ dbt.type_string() }})     as unit_key,
        cast(g.report_line_code as {{ dbt.type_string() }})                        as entity,
        cast('Subsidiary budget rolls up to group budget' as {{ dbt.type_string() }}) as description,
        cast(round(g.group_kes - coalesce(s.sub_kes, 0), 4) as numeric(20,4))      as metric_value,
        cast(1.0 as numeric(20,4))                                                 as threshold,
        {% call zamara_finance.bool_col() %}abs(g.group_kes - coalesce(s.sub_kes, 0)) <= 1.0{% endcall %}                           as passed,
        case when abs(g.group_kes - coalesce(s.sub_kes, 0)) > 1.0
             then {{ dbt.concat(["'Budget roll-up breaks by KES '", "round(g.group_kes - coalesce(s.sub_kes, 0), 2)"]) }}
             else null end                                                         as fail_reason
    from group_income g
    left join sub_income s on s.period = g.period and s.report_line_code = g.report_line_code
),

-- ---- C-17  Uganda equity pickup excluded from the TB union -------------------
tb_periods as (select distinct period from {{ ref('rpt_subsidiary_tb') }}),
c17 as (
    select
        cast('C-17' as {{ dbt.type_string() }})                                    as test_id,
        p.period,
        cast('period' as {{ dbt.type_string() }})                                  as unit_type,
        cast({{ dbt.concat(["'UGANDA|'", "p.period"]) }} as {{ dbt.type_string() }})                     as unit_key,
        cast('UGANDA' as {{ dbt.type_string() }})                                  as entity,
        cast('Uganda associate excluded from the TB union' as {{ dbt.type_string() }}) as description,
        cast((select count(*) from {{ ref('rpt_subsidiary_tb') }} t
              where upper(t.company_name) = 'UGANDA' and t.period = p.period)
             as numeric(20,4))                                                      as metric_value,
        cast(0 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}(select count(*) from {{ ref('rpt_subsidiary_tb') }} t
              where upper(t.company_name) = 'UGANDA' and t.period = p.period) = 0{% endcall %}   as passed,
        case when (select count(*) from {{ ref('rpt_subsidiary_tb') }} t
                   where upper(t.company_name) = 'UGANDA' and t.period = p.period) > 0
             then 'Uganda appears in the TB union — it must be equity-accounted only'
             else null end                                                         as fail_reason
    from tb_periods p
),

-- ---- C-18  FX rate present, per used currency-period-type --------------------
fx_need as (
    select distinct t.functional_ccy as ccy, t.period, rt.rt
    from {{ ref('rpt_subsidiary_tb') }} t
    cross join (select cast('CLOSING' as {{ dbt.type_string() }}) as rt
                union all select cast('AVERAGE' as {{ dbt.type_string() }})) rt
    where t.functional_ccy <> 'KES'
),
c18 as (
    select
        cast('C-18' as {{ dbt.type_string() }})                                    as test_id,
        n.period,
        cast('currency-period-type' as {{ dbt.type_string() }})                    as unit_type,
        cast({{ dbt.concat(["n.ccy", "'|'", "n.period", "'|'", "n.rt"]) }} as {{ dbt.type_string() }})   as unit_key,
        cast(n.ccy as {{ dbt.type_string() }})                                     as entity,
        cast({{ dbt.concat(["'FX rate present ('", "n.rt", "')'"]) }} as {{ dbt.type_string() }})        as description,
        cast(case when f.currency is null then 0 else 1 end as numeric(20,4))      as metric_value,
        cast(1 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}(f.currency is not null){% endcall %}                                                   as passed,
        case when f.currency is null
             then {{ dbt.concat(["'Missing '", "n.rt", "' rate for '", "n.ccy", "' '", "n.period"]) }}
             else null end                                                         as fail_reason
    from fx_need n
    left join {{ ref('stg_fx_rate') }} f
           on f.currency = n.ccy and f.period = n.period and f.rate_type = n.rt
),

-- ---- C-20  Every account with a balance reaches a statement line ------------
c20 as (
    select
        cast('C-20' as {{ dbt.type_string() }})                                    as test_id,
        period,
        cast('company-period-account' as {{ dbt.type_string() }})                  as unit_type,
        cast({{ dbt.concat(["company_name", "'|'", "period", "'|'", "local_account_no"]) }}
             as {{ dbt.type_string() }})                                           as unit_key,
        cast(company_name as {{ dbt.type_string() }})                              as entity,
        cast(description as {{ dbt.type_string() }})                               as description,
        cast(round(amount_after_accruals_local, 4) as numeric(20,4))               as metric_value,
        cast(0.005 as numeric(20,4))                                               as threshold,
        {% call zamara_finance.bool_col() %}not (statement_line_code is null and abs(amount_after_accruals_local) > 0.005){% endcall %} as passed,
        -- An unmapped foreign-currency account still gets a KES figure (see
        -- rpt_subsidiary_tb), so the failure says which fallback produced it.
        -- A fallback rate must never be applied silently.
        case when statement_line_code is null and abs(amount_after_accruals_local) > 0.005
             then
                  {%- set c20_fx_note %}
                  case fx_rate_basis
                         when 'PACK_KES_UNMAPPED'
                         then {{ dbt.concat(["'. KES figure uses a fallback: the client''s own pack KES (rate '", "round(cast(fx_rate_applied as numeric(20,8)), 6)", "')'"]) }}
                         when 'CLOSING_UNMAPPED_FALLBACK'
                         then {{ dbt.concat(["'. KES figure uses a fallback: closing rate '", "round(cast(fx_rate_applied as numeric(20,8)), 6)", "' (no KES in pack)'"]) }}
                         else ''
                     end
                  {%- endset -%}
                  {{ dbt.concat(["'Unmapped account carrying a balance — needs an account_map row'", c20_fx_note]) }}
             else null end                                                         as fail_reason
    from {{ ref('rpt_subsidiary_tb') }}
),

-- ---- C-21  Effective-dated mapping spans do not overlap ----------------------
am as (
    select company_name, local_account_no, statement_line_code,
           cast(effective_from as date) as vf, cast(effective_to as date) as vt
    from {{ ref('stg_account_map') }}
),
am_overlap as (
    select distinct a.company_name, a.local_account_no
    from am a
    join am b
      on b.company_name     = a.company_name
     and b.local_account_no = a.local_account_no
     and (b.vf > a.vf or (b.vf = a.vf and b.statement_line_code > a.statement_line_code))
    where b.vf <= a.vt and a.vf <= b.vt
),
am_group as (
    select company_name, local_account_no, count(*) as spans
    from am group by company_name, local_account_no
),
c21 as (
    select
        cast('C-21' as {{ dbt.type_string() }})                                    as test_id,
        (select p from latest_period)                                              as period,
        cast('company-account' as {{ dbt.type_string() }})                         as unit_type,
        cast({{ dbt.concat(["g.company_name", "'|'", "g.local_account_no"]) }} as {{ dbt.type_string() }}) as unit_key,
        cast(g.company_name as {{ dbt.type_string() }})                            as entity,
        cast('Mapping spans do not overlap' as {{ dbt.type_string() }})            as description,
        cast(g.spans as numeric(20,4))                                             as metric_value,
        cast(1 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}(o.company_name is null){% endcall %}                                                   as passed,
        case when o.company_name is not null
             then 'Overlapping effective-dated mapping spans — would double-count'
             else null end                                                         as fail_reason
    from am_group g
    left join am_overlap o
           on o.company_name = g.company_name and o.local_account_no = g.local_account_no
),

-- ---- C-22  KES TB foots beyond the translation plug (plug not masking unmapped)
c22 as (
    select
        cast('C-22' as {{ dbt.type_string() }})                                    as test_id,
        period,
        cast('entity-period' as {{ dbt.type_string() }})                           as unit_type,
        cast({{ dbt.concat(["company_name", "' '", "period"]) }} as {{ dbt.type_string() }})             as unit_key,
        cast(company_name as {{ dbt.type_string() }})                              as entity,
        cast('Translation plug is not masking unmapped balance' as {{ dbt.type_string() }}) as description,
        cast(round(unmapped_kes, 4) as numeric(20,4))                              as metric_value,
        cast(1.0 as numeric(20,4))                                                 as threshold,
        {% call zamara_finance.bool_col() %}abs(unmapped_kes) <= 1.0{% endcall %}                                                   as passed,
        case when abs(unmapped_kes) > 1.0
             then {{ dbt.concat(["'Unmapped balance KES '", "round(unmapped_kes, 2)", "' hiding in the translation difference'"]) }}
             else null end                                                         as fail_reason
    from {{ ref('int_translation_reserve_plug') }}
),

-- ---- C-25  report_line_map derived from account_map (no orphans) -------------
-- C-25: every income-statement account in the latest period (taxation aside:
-- the management P&L stops before tax) reaches a Group P&L line through
-- report_line_rule (entity x statement line). One unit per account. Until
-- December 2026 this tested the hand-kept report_line_map for orphan rows.
c25_accounts as (
    select company_name, local_account_no, max(description) as description,
           statement_line_code, sum(amount_kes) as amount_kes
    from {{ ref('int_tb_with_accruals') }}
    where statement_type = 'SCI'
      and coalesce(statement_line_code, '') <> 'taxation'
      and period = (select p from latest_period)
    group by company_name, local_account_no, statement_line_code
),
c25 as (
    select
        cast('C-25' as {{ dbt.type_string() }})                                    as test_id,
        (select p from latest_period)                                              as period,
        cast('account' as {{ dbt.type_string() }})                                 as unit_type,
        cast({{ dbt.concat(["a.company_name", "'|'", "a.local_account_no"]) }} as {{ dbt.type_string() }}) as unit_key,
        cast(a.company_name as {{ dbt.type_string() }})                            as entity,
        cast({{ dbt.concat(["coalesce(r.report_line_code, '(none)')", "' <- '", "a.local_account_no"]) }}
             as {{ dbt.type_string() }})                                           as description,
        cast(round(cast(a.amount_kes as numeric(20,4)), 4) as numeric(20,4))       as metric_value,
        cast(0 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}(r.report_line_code is not null){% endcall %}                                           as passed,
        case when r.report_line_code is null
             then {{ dbt.concat(["'Income-statement account '", "a.local_account_no", "' '''", "coalesce(a.description, '')", "''' ('", "coalesce(a.statement_line_code, 'not mapped')", "') has no Group P&L line, so its '", "round(cast(a.amount_kes as numeric(20,2)), 0)", "' KES is left out of the Group P&L'"]) }}
             else null end                                                         as fail_reason
    from c25_accounts a
    left join {{ ref('report_line_rule') }} r
           on r.company_name = a.company_name and r.statement_line_code = a.statement_line_code
),

-- ---- C-27  TB mart reproduces the client's TB after accruals, per account ----
-- The one control that compares what we report with what the client stated,
-- account by account. Every other TB control is internal: C-05 foots each
-- side, C-08 nets the overlay, C-22 checks the plug. None of them can see an
-- overlay that is complete in the pack but missing from the model, because an
-- accrual nets to nil -- which is exactly how Jul-Sep 2026 slipped through.
-- Intake route only: the seed route has no client-stated figure to compare to.
{% if var('tb_source', 'seed') == 'intake' %}
c27_client as (
    select
        entity_code                                                as company_name,
        {{ zamara_finance.year_month_string('period') }}           as period,
        account_code_resolved                                      as local_account_no,
        max(description)                                           as description,
        sum(coalesce(amount_after_accruals_local, ledger_amount_local)) as client_after_accruals
    from {{ source('intake', 'v_tb_snapshot_active') }}
    group by
        entity_code,
        {{ zamara_finance.year_month_string('period') }},
        account_code_resolved
),
c27_model as (
    select
        company_name,
        period,
        local_account_no,
        max(description)                                           as description,
        sum(amount_after_accruals_local)                           as model_after_accruals
    from {{ ref('rpt_subsidiary_tb') }}
    group by company_name, period, local_account_no
),
c27 as (
    select
        cast('C-27' as {{ dbt.type_string() }})                                    as test_id,
        coalesce(c.period, m.period)                                               as period,
        cast('account-period' as {{ dbt.type_string() }})                          as unit_type,
        cast({{ dbt.concat(["coalesce(c.company_name, m.company_name)", "' '", "coalesce(c.period, m.period)", "' '", "coalesce(c.local_account_no, m.local_account_no)"]) }}
             as {{ dbt.type_string() }})                                           as unit_key,
        cast(coalesce(c.company_name, m.company_name) as {{ dbt.type_string() }})  as entity,
        cast(coalesce(c.description, m.description) as {{ dbt.type_string() }})   as description,
        cast(round(coalesce(m.model_after_accruals, 0)
                 - coalesce(c.client_after_accruals, 0), 4) as numeric(20,4))      as metric_value,
        cast(1.0 as numeric(20,4))                                                 as threshold,
        {% call zamara_finance.bool_col() %}abs(coalesce(m.model_after_accruals, 0)
          - coalesce(c.client_after_accruals, 0)) <= 1.0{% endcall %}                           as passed,
        case when abs(coalesce(m.model_after_accruals, 0)
                    - coalesce(c.client_after_accruals, 0)) <= 1.0 then null
             when c.local_account_no is null
             then {{ dbt.concat(["'In the TB mart but not in the client TB: '", "round(m.model_after_accruals, 2)"]) }}
             when m.local_account_no is null
             then {{ dbt.concat(["'In the client TB but missing from the TB mart: '", "round(c.client_after_accruals, 2)"]) }}
             else {{ dbt.concat(["'Differs from the client TB after accruals: ours '", "round(m.model_after_accruals, 2)", "' vs client '", "round(c.client_after_accruals, 2)
        end                                                                        as fail_reason
    from c27_client c
    full outer join c27_model m
           on m.company_name     = c.company_name
          and m.period           = c.period
          and m.local_account_no = c.local_account_no"]) }}
)
{% else %}
c27 as (
    select * from c25 where 1 = 0
)
{% endif %},

-- ---- C-28  Statement control totals tie to the client's SCI and SFP ----------
-- Seven totals per entity-period, ours against the client's own statement tabs
-- (stg_client_statement_totals). C-27 proves the TB matches; this proves what
-- we build from it does: an unmapped expense, a translation difference posted
-- elsewhere, or a classification that differs all move a total here even when
-- the TB is perfect. Tolerance 10 KES: the client's own translation leaves
-- residuals of a few shillings (MENA, DRC), which are not worth an alert.
c28_sci as (
    select
        company_name,
        period,
        -- amount_kes is floating point in the statement marts; cast once here
        -- so every round() below is on numeric.
        cast(sum(case when category_l1 = 'INCOME' then amount_kes else 0 end)
             as numeric(20,4))                                                       as income,
        cast(sum(case when category_l1 = 'EXPENSES' and category_l2 <> 'Taxation'
                      then amount_kes else 0 end) as numeric(20,4))                  as expenses,
        cast(sum(case when category_l2 = 'Taxation' then amount_kes else 0 end)
             as numeric(20,4))                                                       as taxation
    from {{ ref('rpt_subsidiary_sci') }}
    group by company_name, period
),
c28_sfp as (
    select
        company_name,
        period,
        cast(sum(case when category_l1 = 'ASSETS' then amount_kes else 0 end)
             as numeric(20,4))                                                       as assets,
        cast(sum(case when category_l2 = 'Equity' then amount_kes else 0 end)
             as numeric(20,4))                                                       as equity,
        cast(sum(case when category_l1 = 'EQUITY AND LIABILITIES' then amount_kes else 0 end)
             as numeric(20,4))                                                       as equity_and_liabilities
    from {{ ref('rpt_subsidiary_sfp') }}
    group by company_name, period
),
c28_ours as (
              select company_name, period, cast('total_income' as {{ dbt.type_string() }}) as metric, income as ours_value from c28_sci
    union all select company_name, period, 'total_expenses',               expenses                     from c28_sci
    union all select company_name, period, 'profit_before_tax',            income - expenses            from c28_sci
    union all select company_name, period, 'profit_after_tax',             income - expenses - taxation from c28_sci
    union all select company_name, period, 'total_assets',                 assets                       from c28_sfp
    union all select company_name, period, 'total_equity',                 equity                       from c28_sfp
    union all select company_name, period, 'total_equity_and_liabilities', equity_and_liabilities       from c28_sfp
),
c28 as (
    select
        cast('C-28' as {{ dbt.type_string() }})                                    as test_id,
        c.period,
        cast('entity-period-total' as {{ dbt.type_string() }})                     as unit_type,
        cast({{ dbt.concat(["c.company_name", "' '", "c.period", "' '", "c.metric"]) }}
             as {{ dbt.type_string() }})                                           as unit_key,
        cast(c.company_name as {{ dbt.type_string() }})                            as entity,
        cast({{ dbt.concat(["c.statement_type", "' '", "c.client_label"]) }} as {{ dbt.type_string() }}) as description,
        cast(round(coalesce(o.ours_value, 0) - c.client_value, 4) as numeric(20,4)) as metric_value,
        cast(10.0 as numeric(20,4))                                                as threshold,
        {% call zamara_finance.bool_col() %}o.metric is not null
          and abs(coalesce(o.ours_value, 0) - c.client_value) <= 10.0{% endcall %}              as passed,
        case when o.metric is null
             then {{ dbt.concat(["'No '", "c.statement_type", "' for this entity-period in our marts (client shows '", "round(c.client_value, 2)", "')'"]) }}
             when abs(coalesce(o.ours_value, 0) - c.client_value) > 10.0
             then {{ dbt.concat(["c.client_label", "' does not tie: ours '", "round(cast(o.ours_value as numeric(20,4)), 2)", "' vs client '", "round(c.client_value, 2)", "' (difference '", "round(cast(o.ours_value as numeric(20,4)) - c.client_value, 2)", "')'"]) }}
             else null end                                                         as fail_reason
    from {{ ref('stg_client_statement_totals') }} c
    left join c28_ours o
           on o.company_name = c.company_name
          and o.period       = c.period
          and o.metric       = c.metric
),

-- ---- C-29  TB category totals tie to the client's KES consolidated TB -------
-- Per entity-period-category, our translated TB summed by the client's own
-- category names (statement_line.tb_category) against the client's `KES
-- consolidated TB` (stg_client_tb_categories). C-28 checks seven totals; this
-- checks the 25 categories underneath, so an account classified differently —
-- by our map, or because the client reclassified it this month — moves two
-- category totals and is flagged even when every statement total still ties.
-- Unmapped balances appear as their own '(unmapped)' category.
--
-- Built on the client's basis, debit-positive KES: the computed tax is posted
-- both sides (taxation and tax recoverable), and the translation difference is
-- compared on Translation reserve, which is where the client's TB files it even
-- in months its SCI presents it in expenses. Tolerance 100 KES: rounding in the
-- client's own translation leaves a few tens of shillings across categories
-- (MENA), which C-28 already reports at total level.
c29_ours_rows as (
    select t.company_name, t.period,
           coalesce(sl.tb_category, '(unmapped)')                                 as tb_category,
           t.amount_kes * coalesce(sl.sign_multiplier, 1)                          as kes
    from {{ ref('int_tb_with_accruals') }} t
    left join {{ ref('stg_statement_line') }} sl
           on sl.statement_line_code = t.statement_line_code
    union all
    select company_name, period, 'Income Statement-Expenses', tax_adjustment_kes
    from {{ ref('int_computed_tax') }}
    union all
    select company_name, period, 'Tax recoverable', -tax_adjustment_kes
    from {{ ref('int_computed_tax') }}
    union all
    select company_name, period, 'Translation reserve', client_basis_plug_kes
    from {{ ref('int_translation_reserve_plug') }}
),
c29_ours as (
    select company_name, period,
           cast(tb_category as {{ dbt.type_string() }})                            as tb_category,
           cast(sum(kes) as numeric(20,4))                                         as ours_kes
    from c29_ours_rows
    group by company_name, period, tb_category
),
c29 as (
    select
        cast('C-29' as {{ dbt.type_string() }})                                    as test_id,
        coalesce(c.period, o.period)                                               as period,
        cast('entity-period-category' as {{ dbt.type_string() }})                  as unit_type,
        cast({{ dbt.concat(["coalesce(c.company_name, o.company_name)", "' '", "coalesce(c.period, o.period)", "' '", "coalesce(c.tb_category, o.tb_category)"]) }} as {{ dbt.type_string() }}) as unit_key,
        cast(coalesce(c.company_name, o.company_name) as {{ dbt.type_string() }}) as entity,
        cast({{ dbt.concat(["'TB category '", "coalesce(c.tb_category, o.tb_category)"]) }} as {{ dbt.type_string() }}) as description,
        cast(round(coalesce(o.ours_kes, 0) - coalesce(c.client_kes, 0), 4) as numeric(20,4)) as metric_value,
        cast(100.0 as numeric(20,4))                                               as threshold,
        {% call zamara_finance.bool_col() %}abs(coalesce(o.ours_kes, 0) - coalesce(c.client_kes, 0)) <= 100.0{% endcall %}          as passed,
        case when abs(coalesce(o.ours_kes, 0) - coalesce(c.client_kes, 0)) <= 100.0 then null
             when c.tb_category is null
             then {{ dbt.concat(["'We have '", "round(o.ours_kes, 2)", "' in '", "o.tb_category", "'; the client TB has nothing in this category'"]) }}
             when o.tb_category is null
             then {{ dbt.concat(["'Client TB has '", "round(c.client_kes, 2)", "' in '", "c.tb_category", "'; we have nothing in this category'"]) }}
             else {{ dbt.concat([
                      "c.tb_category",
                      "' does not tie: ours '", "round(o.ours_kes, 2)",
                      "' vs client '", "round(c.client_kes, 2)",
                      "' (difference '", "round(o.ours_kes - c.client_kes, 2)",
                      "'). An account may be classified differently, or the client may have reclassified it this month'"]) }}
        end                                                                        as fail_reason
    from {{ ref('stg_client_tb_categories') }} c
    full outer join (
        select * from c29_ours
        where period in (select distinct period from {{ ref('stg_client_tb_categories') }})
    ) o
      on o.company_name = c.company_name
     and o.period       = c.period
     and o.tb_category  = c.tb_category
),

-- ---- C-30  Reference data covers every reporting period ----------------------
-- Monthly reference files are extended by hand, and when one stops early nothing
-- fails: an accrual nets to nil, a missing tax rate posts no tax, a missing
-- budget shows N/A. The accrual overlay stopped at June that way, and so did the
-- C&P / ZATL tax rates, both found only by reconciling to the client. This
-- makes the gap an alert:
--   * a monthly file, once it starts, must cover every trial-balance month up
--     to the latest one (one row per file-period);
--   * an entity carrying a client tax rate in the previous month must carry one
--     this month too, unless its TB now has a taxation account of its own (one
--     row per entity-period).
-- FX rates are C-18's job and are not repeated here.
{% set c30_files = ['budget', 'budget_subsidiary', 'elimination_journal', 'debtor_analysis'] %}
c30_tb_periods as (
    select distinct company_name, cast(period as {{ dbt.type_string() }}) as period
    from {{ ref('int_tb_with_accruals') }}
),
c30_file_periods as (
    {% for f in c30_files %}
    select cast('{{ f }}' as {{ dbt.type_string() }}) as file_name,
           cast(period as {{ dbt.type_string() }})    as period
    from {{ ref('stg_' ~ f) }}
    group by 2
    {% if not loop.last %}union all{% endif %}
    {% endfor %}
),
c30_expected as (
    select f.file_name, p.period
    from (select file_name, min(period) as first_period from c30_file_periods group by file_name) f
    join (select distinct period from c30_tb_periods) p
      on p.period >= f.first_period
),
c30_file_coverage as (
    select
        cast('C-30' as {{ dbt.type_string() }})                                    as test_id,
        e.period,
        cast('file-period' as {{ dbt.type_string() }})                             as unit_type,
        cast({{ dbt.concat(["e.file_name", "' '", "e.period"]) }} as {{ dbt.type_string() }})            as unit_key,
        cast('ALL' as {{ dbt.type_string() }})                                     as entity,
        cast({{ dbt.concat(["'Reference file '", "e.file_name", "' covers the period'"]) }} as {{ dbt.type_string() }}) as description,
        cast(case when h.period is null then 1 else 0 end as numeric(20,4))        as metric_value,
        cast(0 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}h.period is not null{% endcall %}                                                       as passed,
        case when h.period is null
             then {{ dbt.concat(["e.file_name", "' has no rows for '", "e.period", "', although the trial balance does and the file started earlier. Extend the file for this month'"]) }}
             else null end                                                         as fail_reason
    from c30_expected e
    left join (select distinct file_name, period from c30_file_periods) h
           on h.file_name = e.file_name
          and h.period    = e.period
),
c30_tax_rates as (
    select company_name, cast(period as {{ dbt.type_string() }}) as period
    from {{ ref('stg_tax_rate') }}
    group by 1, 2
),
c30_tax_accounts as (
    select company_name, cast(period as {{ dbt.type_string() }}) as period
    from {{ ref('int_tb_with_accruals') }}
    where statement_line_code = 'taxation'
    group by 1, 2
    having abs(sum(amount_kes)) > 0.005
),
c30_entity_periods as (
    select company_name, period,
           lag(period) over (partition by company_name order by period)            as prior_period
    from c30_tb_periods
),
c30_tax as (
    select
        cast('C-30' as {{ dbt.type_string() }})                                    as test_id,
        ep.period,
        cast('entity-period' as {{ dbt.type_string() }})                           as unit_type,
        cast({{ dbt.concat(["'tax_rate '", "ep.company_name", "' '", "ep.period"]) }} as {{ dbt.type_string() }}) as unit_key,
        cast(ep.company_name as {{ dbt.type_string() }})                           as entity,
        cast('Computed tax rate continues from the prior month' as {{ dbt.type_string() }}) as description,
        cast(case when r.period is null and a.period is null then 1 else 0 end as numeric(20,4)) as metric_value,
        cast(0 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}r.period is not null or a.period is not null{% endcall %}                              as passed,
        case when r.period is null and a.period is null
             then {{ dbt.concat(["ep.company_name", "' had a tax rate in '", "ep.prior_period", "' but none in '", "ep.period", "', and its TB has no taxation account, so no tax is charged. Add the tax_rate row'"]) }}
             else null end                                                         as fail_reason
    from c30_entity_periods ep
    join c30_tax_rates rp
      on rp.company_name = ep.company_name
     and rp.period       = ep.prior_period
    left join c30_tax_rates r
           on r.company_name = ep.company_name
          and r.period       = ep.period
    left join c30_tax_accounts a
           on a.company_name = ep.company_name
          and a.period       = ep.period
),
c30 as (
    select * from c30_file_coverage
    union all
    select * from c30_tax
),

-- ---- C-31  Debtor listing ties to TB trade receivables -----------------------
-- Per entity-period, the client listing (rpt_debtor_analysis, KES at closing)
-- against the trial balance's trade_receivables line, for every month a listing
-- exists. A consolidated entity with receivables but no listing fails, and so
-- does a listing with no receivables in the TB. Uganda is equity-accounted and
-- has no TB, so it is out of scope.
c31_debtors as (
    select company_name, period, cast(sum(total_kes) as numeric(20,4)) as kes, count(*) as clients
    from {{ ref('rpt_debtor_analysis') }}
    group by company_name, period
),
c31_tb as (
    select company_name, period, cast(sum(amount_kes) as numeric(20,4)) as kes
    from {{ ref('fct_trial_balance') }}
    where statement_line_code = 'trade_receivables'
      and period in (select distinct period from c31_debtors)
    group by company_name, period
    -- under 1,000 KES is a rounding residue (ZHL carries 1 KES), not a debtor book
    having abs(sum(amount_kes)) >= 1000
),
c31_joined as (
    select coalesce(d.company_name, t.company_name)          as company_name,
           coalesce(d.period, t.period)                      as period,
           d.kes as debtors_kes, d.clients, t.kes as tb_kes
    from c31_debtors d
    full outer join c31_tb t
      on t.company_name = d.company_name and t.period = d.period
),
c31 as (
    select
        cast('C-31' as {{ dbt.type_string() }})                                    as test_id,
        j.period,
        cast('entity-period' as {{ dbt.type_string() }})                           as unit_type,
        cast({{ dbt.concat(["j.company_name", "' '", "j.period"]) }} as {{ dbt.type_string() }})         as unit_key,
        cast(j.company_name as {{ dbt.type_string() }})                            as entity,
        cast('Debtor listing ties to TB trade receivables' as {{ dbt.type_string() }}) as description,
        cast(round(coalesce(j.debtors_kes, 0) - coalesce(j.tb_kes, 0), 4) as numeric(20,4)) as metric_value,
        cast(round(0.01 * abs(coalesce(j.tb_kes, 0)), 4) as numeric(20,4))        as threshold,
        {% call zamara_finance.bool_col() %}j.debtors_kes is not null and j.tb_kes is not null
            and abs(j.debtors_kes - j.tb_kes) <= 0.01 * abs(j.tb_kes){% endcall %}             as passed,
        case when j.debtors_kes is null
             then {{ dbt.concat(["'No debtor listing for '", "j.company_name", "' in '", "j.period", "', although its TB carries trade receivables of '", "round(cast(j.tb_kes as numeric(20,2)), 0)", "' KES'"]) }}
             when j.tb_kes is null
             then {{ dbt.concat(["'Debtor listing of '", "round(cast(j.debtors_kes as numeric(20,2)), 0)", "' KES, but the TB has no trade receivables for '", "j.company_name"]) }}
             when abs(j.debtors_kes - j.tb_kes) > 0.01 * abs(j.tb_kes)
             then {{ dbt.concat(["'Listing '", "round(cast(j.debtors_kes as numeric(20,2)), 0)", "' KES ('", "j.clients", "' lines) vs TB trade receivables '", "round(cast(j.tb_kes as numeric(20,2)), 0)", "' KES: difference '", "round(cast(j.debtors_kes - j.tb_kes as numeric(20,2)), 0)"]) }}
             else null end                                                         as fail_reason
    from c31_joined j
    join {{ ref('stg_entity') }} e
      on e.entity_code = j.company_name
     and e.consolidation_method <> 'Equity'
),

-- ---- C-32  New accounts are reviewed ----------------------------------------
-- An account appearing for the first time, in any month after the entity's
-- first loaded month, is listed for review in that month with the mapping it
-- has (or that it has none) and who mapped it. Every other account passes, so
-- the page reads "n new accounts out of all accounts this month".
c32_first as (
    select company_name, local_account_no, min(period) as first_period
    from {{ ref('rpt_subsidiary_tb') }}
    group by company_name, local_account_no
),
c32_entity_first as (
    select company_name, min(period) as first_period
    from {{ ref('rpt_subsidiary_tb') }}
    group by company_name
),
c32_mapper as (
    select company_name, local_account_no, created_by, created_at,
           row_number() over (partition by company_name, local_account_no
                              order by created_at desc, mapping_id desc) as rn
    from {{ source('intake', 'account_map') }}
    where deleted_at is null
),
c32 as (
    select
        cast('C-32' as {{ dbt.type_string() }})                                    as test_id,
        t.period,
        cast('company-period-account' as {{ dbt.type_string() }})                  as unit_type,
        cast({{ dbt.concat(["t.company_name", "'|'", "t.period", "'|'", "t.local_account_no"]) }}
             as {{ dbt.type_string() }})                                           as unit_key,
        cast(t.company_name as {{ dbt.type_string() }})                            as entity,
        cast(t.description as {{ dbt.type_string() }})                             as description,
        cast(t.amount_after_accruals_kes as numeric(20,4))                         as metric_value,
        cast(0 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}not (t.period = f.first_period and t.period > ef.first_period){% endcall %}             as passed,
        case when t.period = f.first_period and t.period > ef.first_period
             then
                  {%- set c32_mapping %}
                  case when t.statement_line_code is null
                          then 'Not mapped: map it in the intake app (see C-20)'
                          else {{ dbt.concat([
                                   "'Mapped to '", "t.statement_line_code",
                                   "case when m.created_by is null then '' else " ~ dbt.concat(["' by '", "m.created_by"]) ~ " end",
                                   "'. Confirm the mapping is right'"]) }} end
                  {%- endset -%}
                  {{ dbt.concat([
                       "'New account this month, balance '",
                       "round(cast(t.amount_after_accruals_kes as numeric(20,2)), 0)",
                       "' KES. '", c32_mapping]) }}
             else null end                                                         as fail_reason
    from {{ ref('rpt_subsidiary_tb') }} t
    join c32_first f
      on f.company_name = t.company_name and f.local_account_no = t.local_account_no
    join c32_entity_first ef
      on ef.company_name = t.company_name
    left join c32_mapper m
           on m.company_name = t.company_name
          and m.local_account_no = t.local_account_no
          and m.rn = 1
),

-- ---- C-33  Account-map changes since the last build are reviewed -------------
-- Every row of intake.account_map added, edited, end-dated or deleted since the
-- last build whose DQ alerts were SENT is listed, with who did it and why.
-- Unchanged rows pass. Measuring from the last sent build, not merely the last
-- build, means a manual build in between cannot hide a change from the alerts
-- (review on PR #5). Before any alert has been sent the window starts at the
-- previous build (data_quality.dq_run_log), and with no run log at all (a
-- fresh warehouse) it is the last 7 days.
{% set run_log = adapter.get_relation(database=target.database,
                                      schema='data_quality', identifier='dq_run_log') %}
{% set alert_sent = adapter.get_relation(database=target.database,
                                         schema='data_quality', identifier='dq_alert_sent') %}
c33_since as (
    select coalesce(
        {% if run_log is not none and alert_sent is not none %}
        (select max(l.started_at) from {{ run_log }} l
          where l.run_id in (select run_id from {{ alert_sent }} where mode = 'sent')),
        {% endif %}
        {% if run_log is not none %}
        (select max(started_at) from {{ run_log }} where command = 'build'),
        {% endif %}
        {{ zamara_finance.days_ago(7) }}) as since
),
c33 as (
    select
        cast('C-33' as {{ dbt.type_string() }})                                    as test_id,
        (select p from latest_period)                                              as period,
        cast('mapping' as {{ dbt.type_string() }})                                 as unit_type,
        cast({{ dbt.concat(["a.company_name", "'|'", "a.local_account_no", "'|'", "a.mapping_id"]) }}
             as {{ dbt.type_string() }})                                           as unit_key,
        cast(a.company_name as {{ dbt.type_string() }})                            as entity,
        cast({{ dbt.concat(["a.local_account_no", "' -> '", "a.statement_line_code"]) }}
             as {{ dbt.type_string() }})                                           as description,
        cast(a.mapping_id as numeric(20,4))                                        as metric_value,
        cast(0 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}not coalesce(a.created_at > s.since or a.updated_at > s.since
                     or a.deleted_at > s.since, {{ zamara_finance.bool_literal(false) }}){% endcall %}                             as passed,
        case when a.deleted_at > s.since
             then {{ dbt.concat([
                      "'Deleted by '", "coalesce(a.deleted_by, '?')", "' on '",
                      zamara_finance.format_ts_minute('a.deleted_at'),
                      "case when a.delete_reason is null then '' else " ~ dbt.concat(["': '", "a.delete_reason"]) ~ " end"]) }}
             when a.created_at > s.since
             then {{ dbt.concat([
                      "'Added by '", "coalesce(a.created_by, '?')", "' on '",
                      zamara_finance.format_ts_minute('a.created_at'),
                      "', effective from '",
                      "cast(a.effective_from as " ~ dbt.type_string() ~ ")",
                      "case when a.notes is null then '' else " ~ dbt.concat(["': '", "a.notes"]) ~ " end"]) }}
             when a.updated_at > s.since
             then {{ dbt.concat([
                      "'Changed by '", "coalesce(a.updated_by, '?')", "' on '",
                      zamara_finance.format_ts_minute('a.updated_at'),
                      "case when a.effective_to is null then '' else " ~ dbt.concat(["', now effective to '", "cast(a.effective_to as " ~ dbt.type_string() ~ ")"]) ~ " end"]) }}
             else null end                                                         as fail_reason
    from {{ source('intake', 'account_map') }} a
    cross join c33_since s
    where a.deleted_at is null or a.deleted_at > s.since
),

-- ---- C-34  Earnings Listing ties to TB income by month -----------------------
-- Per entity-month, in local currency, the listing's revenue against the month's
-- movement in TB income (rpt_earnings_tb_recon). The listing's YTD-only figures
-- have no month, so they do not count here; the reason shows the YTD gap, which
-- includes them. Reported, never adjusted. Uganda is equity-accounted and has no
-- TB, so it is out of scope. The floor absorbs source rounding.
c34_entity as (
    select company_name, period, max(currency) as currency,
           sum(listing_month_local) as listing_local,
           sum(tb_month_local)      as tb_local,
           sum(ytd_diff_local)      as ytd_gap_local
    from {{ ref('rpt_earnings_tb_recon') }}
    where consolidation_method <> 'Equity'
    group by company_name, period
),
c34 as (
    select
        cast('C-34' as {{ dbt.type_string() }})                                    as test_id,
        j.period,
        cast('entity-period' as {{ dbt.type_string() }})                           as unit_type,
        cast({{ dbt.concat(["j.company_name", "' '", "j.period"]) }} as {{ dbt.type_string() }})         as unit_key,
        cast(j.company_name as {{ dbt.type_string() }})                            as entity,
        cast('Earnings Listing ties to TB income by month' as {{ dbt.type_string() }}) as description,
        cast(round(j.listing_local - j.tb_local, 4) as numeric(20,4))              as metric_value,
        cast(round(greatest(10, 0.0001 * abs(j.tb_local)), 4) as numeric(20,4))    as threshold,
        {% call zamara_finance.bool_col() %}abs(j.listing_local - j.tb_local) <= greatest(10, 0.0001 * abs(j.tb_local)){% endcall %} as passed,
        case when abs(j.listing_local - j.tb_local) > greatest(10, 0.0001 * abs(j.tb_local))
             then {{ dbt.concat(["'Listing '", "round(cast(j.listing_local as numeric(20,2)), 0)", "' vs TB movement '", "round(cast(j.tb_local as numeric(20,2)), 0)", "' '", "j.currency", "': month difference '", "round(cast(j.listing_local - j.tb_local as numeric(20,2)), 0)", "', YTD difference '", "round(cast(j.ytd_gap_local as numeric(20,2)), 0)"]) }}
             else null end                                                         as fail_reason
    from c34_entity j
),

-- ---- C-01 C-02 C-03 C-04 C-06 C-09 C-19  the tb_intake app's upload checks ----
-- One row per app check per entity for each active pack, under the control it
-- evidences (stg_app_check_results / dq_app_check_map). These controls used to
-- be hand-typed in dq_external_results; dq_test_results now prefers these rows.
app_checks as (
    select
        cast(a.test_id as {{ dbt.type_string() }})                                 as test_id,
        a.period,
        cast('app check' as {{ dbt.type_string() }})                               as unit_type,
        cast({{ dbt.concat(["a.check_id", "' '", "a.entity", "' '", "a.period"]) }} as {{ dbt.type_string() }}) as unit_key,
        cast(a.entity as {{ dbt.type_string() }})                                  as entity,
        cast({{ dbt.concat(["a.check_id", "': '", "a.check_title"]) }} as {{ dbt.type_string() }})       as description,
        cast(coalesce(a.affected_count, 0) as numeric(20,4))                       as metric_value,
        cast(0 as numeric(20,4))                                                   as threshold,
        {% call zamara_finance.bool_col() %}a.status = 'pass'{% endcall %}                                                          as passed,
        case when a.status = 'fail'
             then cast({{ dbt.concat(["'Upload check '", "a.check_id", "': '", "a.message"]) }} as {{ dbt.type_string() }})
             else null end                                                         as fail_reason
    from {{ ref('stg_app_check_results') }} a
)

select * from c05
union all select * from c08
union all select * from c11
union all select * from c12
union all select * from c17
union all select * from c18
union all select * from c20
union all select * from c21
union all select * from c22
union all select * from c25
union all select * from c27
union all select * from c28
union all select * from c29
union all select * from c30
union all select * from c31
union all select * from c32
union all select * from c33
union all select * from c34
union all select * from app_checks
