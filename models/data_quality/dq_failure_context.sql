{{
  config(
    materialized = 'table',
    tags = ['data_quality', 'dq', 'alerts']
  )
}}

-- =============================================================================
-- dq_failure_context — the facts behind each failed check unit, so an alert
-- can say what is wrong, why, and what to do, rather than repeat the check.
-- One row per row of dq_test_failures. Facts only; Scripts/send_dq_alerts.py
-- turns them into sentences.
--
--   issue_key        unit_key without its period, so the same issue in several
--                    months groups together (C&P Tax recoverable, Jan..Sep)
--   amount_kes       the size of the issue in KES, for sorting and display
--
--   C-29  a category that does not tie to the client's TB. When another
--         category is off by the same amount the other way (partner_category),
--         the amount is classified differently: ours in one, the client's in
--         the other. On the side where we hold more, account_* names our
--         account whose balance best explains the gap (account_exact when it
--         explains it on its own). The other side of the pair is is_secondary,
--         so the alert tells the story once. partner_line_* says which of our
--         statement lines roll up to the client's category; none means
--         re-mapping cannot fix it and Finance has to decide the treatment.
--         The client's TB tab carries no account codes, so the client's own
--         account cannot be named: only ours.
--   C-20  the unmapped account, with its balance in KES.
--   C-22, C-28, C-29 (unmapped)  the unmapped accounts in that entity-month.
--   C-28  linked_unmapped_kes: the C-22 unmapped balance in the same month,
--         when it is the size of the C-28 difference (the cause).
--   C-34  the two revenue lines with the largest month differences.
-- =============================================================================

with f as (
    select
        f.*,
        cast(replace(f.unit_key, f.period, '') as {{ dbt.type_string() }})      as key_without_period
    from {{ ref('dq_test_failures') }} f
),

tb as (
    select
        company_name,
        period,
        local_account_no,
        description,
        statement_line_code,
        line_label,
        functional_ccy,
        coalesce(tb_category, '(unmapped)')                                  as tb_category,
        amount_after_accruals_local                                          as amount_local,
        amount_after_accruals_kes                                            as amount_kes,
        -- the basis C-29 compares on: client-signed KES
        amount_after_accruals_kes * coalesce(sign_multiplier, 1)             as kes_client_basis
    from {{ ref('rpt_subsidiary_tb') }}
    where abs(amount_after_accruals_local) > 0.005
),

lines_per_category as (
    select
        tb_category,
        count(*)                                                             as line_count,
        max(line_label)                                                      as line_label
    from {{ ref('stg_statement_line') }}
    where tb_category is not null
    group by tb_category
),

-- ---- unmapped accounts per entity-month (C-20, C-22, C-28, C-29) ------------
unmapped as (
    select
        company_name,
        period,
        count(*)                                                             as unmapped_count,
        sum(amount_kes)                                                      as unmapped_kes,
        {{ dbt.listagg(dbt.concat(['local_account_no', "' '", 'description']), "', '",
                       'order by abs(amount_kes) desc', 3) }}                as unmapped_accounts
    from tb
    where statement_line_code is null
    group by company_name, period
),

-- ---- C-29 -------------------------------------------------------------------
c29 as (
    select
        f.*,
        cast(replace(f.description, 'TB category ', '') as {{ dbt.type_string() }}) as category
    from f
    where f.test_id = 'C-29'
),

c29_pairs as (
    select
        a.unit_key,
        b.category                                                           as partner_category,
        row_number() over (
            partition by a.unit_key
            order by abs(a.metric_value + b.metric_value), b.unit_key
        )                                                                    as rn
    from c29 a
    join c29 b
      on b.entity = a.entity
     and b.period = a.period
     and b.unit_key <> a.unit_key
     and abs(a.metric_value + b.metric_value)
         <= case when abs(a.metric_value) * 0.005 > 100 then abs(a.metric_value) * 0.005 else 100 end
),

c29_accounts as (
    select
        c.unit_key,
        t.local_account_no,
        t.description,
        t.line_label,
        t.kes_client_basis,
        row_number() over (
            partition by c.unit_key
            order by abs(t.kes_client_basis - c.metric_value), abs(t.kes_client_basis) desc
        )                                                                    as rn
    from c29 c
    join tb t
      on t.company_name = c.entity
     and t.period       = c.period
     and t.tb_category  = c.category
    where c.metric_value > 0
),

c29_context as (
    select
        c.unit_key,
        c.category,
        p.partner_category,
        coalesce(p.partner_category is not null and c.metric_value < 0, false) as is_secondary,
        a.local_account_no                                                   as account_no,
        a.description                                                        as account_description,
        a.line_label                                                         as account_line_label,
        a.kes_client_basis                                                   as account_kes,
        coalesce(abs(a.kes_client_basis - c.metric_value)
                 <= case when abs(c.metric_value) * 0.005 > 100 then abs(c.metric_value) * 0.005 else 100 end,
                 false)                                                      as account_exact,
        coalesce(pl.line_count, 0)                                           as partner_line_count,
        pl.line_label                                                        as partner_line_label,
        coalesce(cl.line_count, 0)                                           as category_line_count
    from c29 c
    left join c29_pairs p
           on p.unit_key = c.unit_key and p.rn = 1
    left join c29_accounts a
           on a.unit_key = c.unit_key and a.rn = 1
    left join lines_per_category pl
           on pl.tb_category = p.partner_category
    left join lines_per_category cl
           on cl.tb_category = c.category
),

-- ---- C-20 -------------------------------------------------------------------
c20_context as (
    select
        f.unit_key,
        t.local_account_no                                                   as account_no,
        t.description                                                        as account_description,
        t.amount_kes                                                         as account_kes,
        t.amount_local                                                       as account_local,
        t.functional_ccy
    from f
    join tb t
      on t.company_name = f.entity
     and t.period       = f.period
     and {{ dbt.concat(['t.company_name', "'|'", 't.period', "'|'", 't.local_account_no']) }} = f.unit_key
    where f.test_id = 'C-20'
),

-- ---- C-28: is the difference the unmapped balance? ---------------------------
c22 as (
    select entity, period, metric_value as unmapped_in_plug_kes
    from f
    where test_id = 'C-22'
),

-- ---- C-34: which revenue lines drive the month's gap ------------------------
c34_lines as (
    select
        company_name,
        period,
        max(currency)                                                        as currency,
        max(fx_rate_average)                                                 as fx_rate_average,
        {{ dbt.listagg(dbt.concat(["coalesce(line_label, statement_line_code)", "' '",
                                   "cast(round(month_diff_local, 0) as " ~ dbt.type_string() ~ ")"]),
                       "'; '", 'order by abs(month_diff_local) desc', 2) }} as top_lines
    from {{ ref('rpt_earnings_tb_recon') }}
    where abs(month_diff_local) >= 1
    group by company_name, period
)

select
    f.test_id,
    f.unit_key,
    f.entity,
    f.period,
    f.key_without_period                                                     as issue_key,

    cast(case
        when f.test_id in ('C-11', 'C-22', 'C-28', 'C-29', 'C-31') then f.metric_value
        when f.test_id = 'C-20' then c20.account_kes
        when f.test_id = 'C-34' then f.metric_value * c34.fx_rate_average
    end as numeric(20, 2))                                                   as amount_kes,

    c29.category,
    c29.partner_category,
    coalesce(c29.is_secondary, false)                                        as is_secondary,
    c29.partner_line_count,
    c29.partner_line_label,
    c29.category_line_count,
    coalesce(c29.account_no, c20.account_no)                                 as account_no,
    coalesce(c29.account_description, c20.account_description)               as account_description,
    c29.account_line_label,
    cast(coalesce(c29.account_kes, c20.account_kes) as numeric(20, 2))       as account_kes,
    coalesce(c29.account_exact, false)                                       as account_exact,
    cast(c20.account_local as numeric(20, 2))                                as account_local,
    c20.functional_ccy,

    u.unmapped_count,
    cast(u.unmapped_kes as numeric(20, 2))                                   as unmapped_kes,
    u.unmapped_accounts,
    cast(case
        when f.test_id = 'C-28'
         and abs(abs(f.metric_value) - abs(c22.unmapped_in_plug_kes))
             <= case when abs(f.metric_value) * 0.005 > 100 then abs(f.metric_value) * 0.005 else 100 end
        then c22.unmapped_in_plug_kes
    end as numeric(20, 2))                                                   as linked_unmapped_kes,

    c34.currency                                                             as earnings_currency,
    c34.top_lines                                                            as earnings_top_lines

from f
left join c29_context c29
       on c29.unit_key = f.unit_key and f.test_id = 'C-29'
left join c20_context c20
       on c20.unit_key = f.unit_key and f.test_id = 'C-20'
left join unmapped u
       on u.company_name = f.entity
      and u.period       = f.period
      and f.test_id in ('C-20', 'C-22', 'C-28', 'C-29')
left join c22
       on c22.entity = f.entity
      and c22.period = f.period
      and f.test_id  = 'C-28'
left join c34_lines c34
       on c34.company_name = f.entity
      and c34.period       = f.period
      and f.test_id        = 'C-34'
