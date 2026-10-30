{{
  config(
    materialized = 'view',
    tags = ['staging', 'intake', 'data_quality']
  )
}}

-- =============================================================================
-- stg_client_statement_totals — the client's own SCI and SFP control totals,
-- per entity per period, on our presentation basis.
--
-- The tb_intake app lands every cell of the pack's statement tabs in
-- intake.tb_statement_extract. This model keeps the seven labelled totals the
-- SCI Detailed and SFP Detailed tabs carry for every entity column, so control
-- C-28 can compare them with rpt_subsidiary_sci / _sfp:
--
--     SCI  Total Income · Total Expenses · Profit Before Tax · Profit After Tax
--     SFP  Total Assets · Total equity · Total Equity and Liabilities
--
-- Three things worth knowing:
--
--  1. **Signs.** The client states figures debit-positive, so income, profit
--     and equity are negative. `client_value` applies sign_to_presentation so
--     it reads like our marts (income and equity positive).
--  2. **First occurrence wins.** February's SCI Detailed carries 'Profit Before
--     Tax' twice; the second row is profit after tax under the wrong label, and
--     that month has no 'Profit After Tax' row. Taking the first row per label
--     keeps the real PBT and leaves February's PAT unevaluated rather than
--     testing it against a mislabelled figure.
--  3. **Entity columns are the client's names.** The five that differ from our
--     codes are mapped below; any other heading passes through unchanged, so
--     a new or renamed column surfaces in C-28 as unmatched instead of
--     silently dropping out.
--
-- January is absent by design: that pack has group-only 'SCI' / 'SFP' tabs,
-- not the per-entity Detailed ones.
-- =============================================================================

with uploads as (
    select upload_id
    from {{ source('intake', 'tb_upload') }}
    where status = 'active'
),

cells as (
    select
        s.period,
        s.tab_name,
        s.column_label,
        s.label,
        s.value,
        row_number() over (
            partition by s.period, s.tab_name, s.column_label, s.label
            order by s.source_row_no
        )                                                     as occurrence
    from {{ source('intake', 'tb_statement_extract') }} s
    join uploads u
      on u.upload_id = s.upload_id
    where s.tab_name in ('SCI Detailed', 'SFP Detailed')
),

metric_map as (
    select cast('Total Income' as {{ dbt.type_string() }})   as label,
           cast('total_income' as {{ dbt.type_string() }})   as metric,
           cast('SCI' as {{ dbt.type_string() }})            as statement_type,
           -1                                                as sign_to_presentation
    union all select 'Total Expenses',               'total_expenses',               'SCI',  1
    union all select 'Profit Before Tax',            'profit_before_tax',            'SCI', -1
    union all select 'Profit After Tax',             'profit_after_tax',             'SCI', -1
    union all select 'Total Assets',                 'total_assets',                 'SFP',  1
    union all select 'Total equity',                 'total_equity',                 'SFP', -1
    union all select 'Total Equity and Liabilities', 'total_equity_and_liabilities', 'SFP', -1
),

entity_map as (
    select cast('c & p' as {{ dbt.type_string() }})          as column_key,
           cast('C&P' as {{ dbt.type_string() }})            as company_name
    union all select 'zaaib rwanda',   'RWANDA'
    union all select 'zpal malawi',    'MALAWI'
    union all select 'zamara mena',    'MENA'
    union all select 'zamara nigeria', 'NIGERIA'
)

select
    coalesce(e.company_name, c.column_label)                  as company_name,
    {{ zamara_finance.year_month_string('c.period') }}        as period,
    m.statement_type,
    m.metric,
    c.label                                                   as client_label,
    cast(c.value as numeric(20, 4))                           as client_value_as_stated,
    cast(c.value * m.sign_to_presentation as numeric(20, 4))  as client_value
from cells c
join metric_map m
  on m.label = c.label
left join entity_map e
       on e.column_key = lower(trim(c.column_label))
where c.occurrence = 1
