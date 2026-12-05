{{
  config(
    materialized = 'view',
    tags = ['staging', 'intake', 'data_quality']
  )
}}

-- =============================================================================
-- stg_client_tb_categories — the client's own KES trial balance, summed by the
-- category they file each row under, per entity per period.
--
-- The tb_intake app lands every numeric cell of the pack's `KES consolidated TB`
-- tab in intake.tb_statement_extract. Each row's `label` is the client's
-- category from column A ("Borrowings", "Tax recoverable", "Income
-- Statement-Expenses", ...): the same names our statement lines carry in
-- statement_line.tb_category. Control C-29 compares the two, so an account that
-- is classified differently from the client — by our map, or because the client
-- reclassified it this month — shows as a pair of category totals that move.
--
-- Three things worth knowing:
--
--  1. **Values are as the client states them**: KES, debit-positive.
--  2. **'Profit/loss' is excluded.** It is the client's derived profit for the
--     period, not an account balance, and its definition is not stable (absent
--     in July 2026, PBT in August, PAT in September).
--  3. **Entity columns are the client's names.** They are mapped to our codes
--     below; an unknown heading passes through unchanged, so a new or renamed
--     column surfaces in C-29 rather than silently dropping out.
--
-- The tab does not carry the account code, so this works at category level, not
-- per account. A per-account comparison needs the intake parser to land
-- column B too.
-- =============================================================================

with uploads as (
    select upload_id
    from {{ source('intake', 'tb_upload') }}
    where status = 'active'
),

cells as (
    select
        s.period,
        s.column_label,
        trim(s.label)                                         as tb_category,
        s.value
    from {{ source('intake', 'tb_statement_extract') }} s
    join uploads u
      on u.upload_id = s.upload_id
    where s.tab_name = 'KES consolidated TB'
      and trim(s.label) <> 'Profit/loss'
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
    c.tb_category,
    cast(sum(c.value) as numeric(20, 4))                      as client_kes
from cells c
left join entity_map e
       on e.column_key = lower(trim(c.column_label))
group by 1, 2, 3
