{{
  config(
    materialized = 'view',
    tags = ['intermediate', 'mapping']
  )
}}

-- =============================================================================
-- int_account_mapping
--
-- Joins the unioned GL Entries to the local CoA and to the account map
-- (which maps (Company_Name, G_L_Account_No) -> statement_line_code).
-- stg_account_map is the only place that knows where the map lives:
-- intake.account_map, written by the tb_intake app, or the legacy seed.
--
-- Output renames BC PascalCase columns to lowercase snake_case business names.
-- From this point downstream, BC field naming disappears.
-- =============================================================================

-- The trial balance arrives by one of two routes, selected by the tb_source
-- var (see dbt_project.yml). Both present the same minimal shape, so nothing
-- below this CTE knows or cares which one ran.
--
--   intake  one model, all eleven entities, year-to-date as the client states
--           it. No period cross-join: the cumulative balance IS the source
--           value, which is what closes the fiscal-year gap (pt.16).
--   seed    the bronze movement seeds re-accumulated by stg_gl_entry's cross
--           join, plus MENA through its own descriptive model.
--
{% if var('tb_source', 'seed') == 'intake' %}

with all_lines as (
    select
        "Company_Name",
        "G_L_Account_No",
        "Description",
        cast("Amount"     as numeric(20, 4)) as "Amount",
        cast("Amount_KES" as numeric(20, 4)) as "Amount_KES",
        cast("Amount_KES_Pack" as numeric(20, 4)) as "Amount_KES_Pack",
        period
    from {{ ref('stg_tb_snapshot') }}
),

{% else %}

with gl as (
    select * from {{ ref('stg_gl_entry') }}
),

mena as (
    select
        "Company_Name",
        "G_L_Account_No",
        "Description",
        cast("Amount"     as numeric(20, 4)) as "Amount",
        cast("Amount_KES" as numeric(20, 4)) as "Amount_KES",
        cast("Amount_KES" as numeric(20, 4)) as "Amount_KES_Pack",
        period
    from {{ ref('stg_mena_descriptive_tb') }}
),

-- Nigeria flows through stg_gl_entry with real BC codes (as of the multi-month
-- TB workbooks). The old stg_nigeria_descriptive_tb model is retired.

-- Bring the standard-entity GL into the same minimal shape as MENA
gl_minimal as (
    select
        "Company_Name",
        "G_L_Account_No",
        "Description",
        cast("Amount" as numeric(20, 4))    as "Amount",
        cast(null     as numeric(20, 4))    as "Amount_KES",  -- standard entities aren't pre-translated
        cast(null     as numeric(20, 4))    as "Amount_KES_Pack",  -- the seeds carry no KES column
        period
    from gl
),

all_lines as (
    select * from gl_minimal
    union all select * from mena
),

{% endif %}

coa as (
    select * from {{ ref('stg_gl_account') }}
),

account_map as (
    select * from {{ ref('stg_account_map') }}
),

periods as (
    select * from {{ ref('stg_report_periods') }}
),

statement_line as (
    select * from {{ ref('stg_statement_line') }}
)

select
    l."Company_Name"                              as company_name,
    l."G_L_Account_No"                            as local_account_no,
    l."Description"                               as description,
    l.period                                      as period,

    coa."Name"                                    as account_name,
    coa."Account_Type"                            as account_type,
    coa."Income_Balance"                          as income_balance,
    coa."Account_Category"                        as account_category,

    am.statement_line_code                         as statement_line_code,
    sl.statement_type                              as statement_type,    -- 'SCI' | 'SFP'
    sl.sign_multiplier                             as sign_multiplier,
    sl.category_l1                                 as category_l1,
    sl.category_l2                                 as category_l2,
    sl.category_l3                                 as category_l3,
    sl.line_label                                  as line_label,
    sl.line_order                                  as line_order,

    cast(l."Amount"     as numeric(20, 4))        as amount_local,
    -- An unmapped account has no statement type, so no rule says whether it
    -- translates at closing or average. The client's own KES column already
    -- made that call, so an unmapped account takes it; downstream prefers a
    -- pre-supplied figure wherever one exists. Mapped accounts are unaffected.
    -- Where the pack has no KES figure, rpt_subsidiary_tb falls back to closing
    -- and labels the row CLOSING_UNMAPPED_FALLBACK.
    cast(case when am.statement_line_code is null
              then coalesce(l."Amount_KES", l."Amount_KES_Pack")
              else l."Amount_KES"
         end as numeric(20, 4))                    as amount_kes_presupplied

from all_lines l
left join coa
       on coa."Company_Name"    = l."Company_Name"
      and coa."G_L_Account_No"  = l."G_L_Account_No"
-- Date-aware mapping join. The client does re-classify accounts mid-year — C&P's
-- Withholding IncomeTax sits under Other receivables to May and moves to Tax
-- recoverable in June — so account_map can hold more than one row per account,
-- each valid for a span of periods. Joining on company and account alone (as
-- this model did) either picked an arbitrary row or fanned the fact out.
-- effective_from / effective_to are inclusive and must not overlap for the same
-- (company, account); assert_account_map_no_overlaps enforces that.
left join periods rp
       on rp.period            = l.period
left join account_map am
       on am.company_name       = l."Company_Name"
      and am.local_account_no   = l."G_L_Account_No"
      and rp.period_end        >= cast(am.effective_from as date)
      and rp.period_end        <= cast(am.effective_to   as date)
left join statement_line sl
       on sl.statement_line_code = am.statement_line_code
