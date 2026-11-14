{{
  config(
    materialized = 'view',
    tags = ['staging', 'coa', 'core_entities']
  )
}}

-- =============================================================================
-- stg_gl_account — the per-entity chart of accounts. PK is
-- (Company_Name, G_L_Account_No).
--
-- Two routes, selected by the tb_source var, the same one that selects the
-- trial balance itself (see dbt_project.yml).
--
--   intake  the account list is derived from intake.v_tb_snapshot_active --
--           every account any active pack carries, named by the client's own
--           description -- and left-joined to the gl_account_attributes
--           reference seed for its classification.
--   seed    the bronze gl_account_* seeds, rebuilt from the packs by
--           reseed_from_packs.py.
--
-- Why the split, on the intake route
-- ----------------------------------
-- The chart is two different things bolted together. **Which accounts exist
-- and what they are called** changes every month, and intake already carries
-- it. **How an account is classified** -- Account_Category, Income_Balance,
-- Debit_Credit -- does not change monthly, and most of it never came from the
-- packs at all: only Nigeria's tab has a Category column, so the populated
-- half predates them and has been carried forward by merge_gl_account ever
-- since.
--
-- Keeping those apart is what retires reseed_from_packs.py from the monthly
-- routine. A new account now gets its name automatically; classifying one is
-- a deliberate edit to a small reviewable seed, and nothing breaks if nobody
-- makes it -- the join is a left join and the columns simply stay null.
--
-- Uganda is unioned from its seed on both routes. It is equity-accounted, so
-- it is absent from intake by design and reaches the statements through
-- stg_uganda_associate.
--
-- Note on the columns: Account_Type, Account_Category, Income_Balance and
-- Debit_Credit are carried for completeness and for anyone reading the chart
-- directly. Nothing downstream branches on them -- int_account_mapping is the
-- only consumer, it passes them through, and no mart exposes them -- so the
-- sparser classification on this route changes no reported figure.
-- =============================================================================

{% if var('tb_source', 'seed') == 'intake' %}

with snapshot as (
    select
        entity_code                as company_name,
        account_code_resolved      as local_account_no,
        description,
        category_raw,
        period,
        -- The latest period's description wins, which is what the reseed's own
        -- chart merge does: an account renamed mid-year keeps its current name.
        row_number() over (
            partition by entity_code, account_code_resolved
            order by period desc
        ) as recency
    from {{ source('intake', 'v_tb_snapshot_active') }}
    where account_code_resolved is not null
      and account_code_resolved <> ''
),

latest as (
    select * from snapshot where recency = 1
),

attributes as (
    select * from {{ ref('stg_gl_account_attributes') }}
),

derived as (
    select
        l.company_name                                    as "Company_Name",
        l.local_account_no                                as "G_L_Account_No",
        cast(l.description as {{ dbt.type_string() }})    as "Name",
        cast('Posting' as {{ dbt.type_string() }})        as "Account_Type",

        -- Reference seed first; the pack's own Category column (Nigeria only)
        -- as the fallback, so a newly classified account needs no edit here.
        cast(coalesce(nullif(a.account_category, ''), nullif(l.category_raw, ''))
             as {{ dbt.type_string() }})                  as "Account_Category",

        cast(coalesce(
                nullif(a.income_balance, ''),
                case
                    when lower(trim(coalesce(l.category_raw, '')))
                         in ('income', 'expenses', 'expense') then 'Income Statement'
                    when trim(coalesce(l.category_raw, '')) <> '' then 'Balance Sheet'
                end
             ) as {{ dbt.type_string() }})                as "Income_Balance",

        cast(nullif(a.debit_credit, '') as {{ dbt.type_string() }}) as "Debit_Credit",

        cast('true'  as {{ dbt.type_string() }})          as "Direct_Posting",
        cast('false' as {{ dbt.type_string() }})          as "Blocked",
        cast(0 as int)                                    as "Indentation",
        cast(null as {{ dbt.type_string() }})             as "Totaling",
        cast(null as {{ dbt.type_string() }})             as "Consol_Translation_Method"

    from latest l
    left join attributes a
           on a.company_name      = l.company_name
          and a.local_account_no  = l.local_account_no
),

unioned as (
    select * from derived
    union all
    -- Uganda: equity-accounted, absent from intake by design.
    select {{ zamara_finance.gl_account_column_list('UGANDA') }}
    from {{ source('bronze_source', 'gl_account_uganda_assoc') }}
)

{% else %}

with unioned as (

    select {{ zamara_finance.gl_account_column_list('ZAAC')    }} from {{ source('bronze_source', 'gl_account_zaac')          }}
    union all
    select {{ zamara_finance.gl_account_column_list('ZARIB')   }} from {{ source('bronze_source', 'gl_account_zarib')         }}
    union all
    select {{ zamara_finance.gl_account_column_list('ZAMRE')   }} from {{ source('bronze_source', 'gl_account_zamre')         }}
    union all
    select {{ zamara_finance.gl_account_column_list('ZHL')     }} from {{ source('bronze_source', 'gl_account_zhl')           }}
    union all
    select {{ zamara_finance.gl_account_column_list('ZATL')    }} from {{ source('bronze_source', 'gl_account_zatl')          }}
    union all
    select {{ zamara_finance.gl_account_column_list('C&P')     }} from {{ source('bronze_source', 'gl_account_c_p')           }}
    union all
    select {{ zamara_finance.gl_account_column_list('MENA')    }} from {{ source('bronze_source', 'gl_account_mena')          }}
    union all
    select {{ zamara_finance.gl_account_column_list('MALAWI')  }} from {{ source('bronze_source', 'gl_account_malawi')        }}
    union all
    select {{ zamara_finance.gl_account_column_list('NIGERIA') }} from {{ source('bronze_source', 'gl_account_nigeria')       }}
    union all
    select {{ zamara_finance.gl_account_column_list('RWANDA')  }} from {{ source('bronze_source', 'gl_account_rwanda')        }}
    union all
    select {{ zamara_finance.gl_account_column_list('DRC')     }} from {{ source('bronze_source', 'gl_account_drc')           }}
    union all
    select {{ zamara_finance.gl_account_column_list('UGANDA')  }} from {{ source('bronze_source', 'gl_account_uganda_assoc') }}

)

{% endif %}

select * from unioned
