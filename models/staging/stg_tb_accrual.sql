{{
  config(
    materialized = 'view',
    tags = ['staging', 'accruals']
  )
}}

-- =============================================================================
-- stg_tb_accrual — the client's accrual overlay, per account per period.
--
-- The individual TB tabs carry five columns: A/C No, Description, Amount,
-- Accruals, Amount After Accruals. Finance wants all five in Power BI, and the
-- overlay also rejoins the chain through int_tb_accrual_mapped so the statements
-- carry the client's reported (post-accrual) figures.
--
-- TWO ROUTES, selected by the tb_source var, as everywhere else in the project.
--
--   intake  read straight off intake.v_tb_snapshot_active, which already lands
--           all five of the client's columns. Nothing to maintain by hand: a
--           month that is uploaded is a month whose accruals are present.
--   seed    the hand-built accrual overlay, produced by
--           Scripts/extract_accruals.py. Monthly MOVEMENTS, accumulated here by
--           cross-joining the period spine.
--
--           Since migration 0004 this branch reads it through
--           `reference_source()`, so "seed" now means intake.tb_accrual --
--           the app's Reference data screen -- and the tb_accrual.csv seed is
--           one level further back, under `--vars 'reference_source: seed'`.
--           The branch keeps its name because `tb_source` selects between the
--           TB pack and the hand-maintained overlay, which is still what it
--           does; where the overlay is STORED is the other var's business.
--
-- WHY THE SWITCH. The seed duplicated data the warehouse already held, and was
-- kept in step by a script carrying its own month list in Scripts/mapping/
-- packlib.py -- separate from the one in reseed_from_packs.py. That list stopped
-- at June while the trial balance ran to September, so for three months the
-- overlay was silently empty: ZAAC alone carries 535.5m gross in August and
-- 679.4m in September, sitting on the wrong statement lines, and because an
-- accrual nets to nil the trial balance still footed and no check fired. The
-- intake route cannot fall behind, because it is the same rows as the TB.
--
-- THE OVERLAY IS THE RESIDUAL, NOT THE ACCRUALS COLUMN (pt.10). The client
-- sometimes posts an adjustment straight into the netted column and leaves the
-- Accruals cell at zero -- their March tax journal does exactly that. Taking
-- `netted - pre-accrual ledger` makes "bronze + overlay = the reported figure"
-- true by construction for every row. Reading `accruals_local` instead would
-- silently drop those adjustments.
--
-- `ledger_amount_local` is the pre-accrual ledger balance, the single derived
-- column intake carries; `amount_after_accruals_local` is the client's netted
-- column as stated, and is null for the eight entities that have no such column,
-- where the residual is therefore nil.
--
-- VERIFIED against the seed before the switch: for 2026-08 and 2026-09 this
-- reproduces every account the seed holds, with zero mismatches and gross
-- agreement to two cents (the seed's rounding, accumulated from movements).
--
-- `client_column` carried the client's own column HEADING on the seed route.
-- Intake does not land the heading, so this route reports which rule produced
-- the figure instead. Both are non-null wherever an accrual exists, which is
-- what rpt_subsidiary_tb.has_client_accrual keys off.
-- =============================================================================

{% if var('tb_source', 'seed') == 'intake' %}

with snapshot as (
    select * from {{ source('intake', 'v_tb_snapshot_active') }}
),

by_account as (
    select
        entity_code                                       as company_name,
        {{ zamara_finance.year_month_string('period') }}  as period,
        account_code_resolved                             as local_account_no,
        max(description)                                  as description,

        -- the residual: netted minus pre-accrual. Nil where the client's tab
        -- carries no netted column, because coalesce then cancels the terms.
        sum(
            coalesce(amount_after_accruals_local, ledger_amount_local)
            - ledger_amount_local
        )                                                 as accrual_local,

        -- did the client actually populate an Accruals cell, or is this figure
        -- only visible as the difference? Portable form -- no filter clause.
        sum(case when accruals_local is not null then 1 else 0 end) as stated_cells

    from snapshot
    group by
        entity_code,
        {{ zamara_finance.year_month_string('period') }},
        account_code_resolved
)

select
    company_name,
    period,
    local_account_no,
    description,
    cast(accrual_local as numeric(20, 4))                 as accrual_local,
    case when stated_cells > 0 then 'client accrual column'
         else 'derived: netted - ledger' end              as client_column,
    period                                                as movement_period
from by_account
where abs(accrual_local) > 0.005

{% else %}

with accrual as (
    -- Through `reference_source()` since migration 0004: the accrual table is
    -- written by the app's Reference data screen, and the seed is the
    -- historical fallback under `--vars 'reference_source: seed'`.
    {{ reference_source('tb_accrual', [
        'company_name',
        'period',
        'local_account_no',
        'description',
        'accrual_local',
        'client_column',
        'source_tab',
    ]) }}
),

periods as (
    select * from {{ ref('stg_report_periods') }}
)

select
    a.company_name,
    p.period,
    a.local_account_no,
    a.description,
    cast(a.accrual_local as numeric(20, 4))   as accrual_local,
    a.client_column,
    cast(a.period as varchar(7))              as movement_period

from accrual a
cross join periods p
where p.period_end >= cast({{ dbt.concat(["a.period", "'-01'"]) }} as date)

{% endif %}
