{{
  config(
    materialized = 'view',
    tags = ['staging', 'tb', 'intake']
  )
}}

-- =============================================================================
-- stg_tb_snapshot — the trial balance, read from the intake schema.
--
-- The replacement for the bronze `gl_entry_*` seeds. Where those hold monthly
-- MOVEMENTS that downstream re-accumulates into a year-to-date position, the
-- intake schema holds the year-to-date figure the client's own pack states,
-- for every entity-period. So this model does not cross-join a period spine
-- and does not accumulate anything: the cumulative balance is the source
-- value.
--
-- Three consequences worth knowing:
--
--  1. **It closes the fiscal-year gap (pt.16).** The seed route accumulated
--     inception-to-date with no lower bound, so the SCI would never have reset
--     at a year boundary. The pack's own year-to-date resets, so a snapshot at
--     the year-start month *is* the opening position. The defect becomes data.
--
--  2. **It is the more accurate side.** The seeds store each movement rounded
--     to two decimals, so nine months of accumulation drifts from the client's
--     stated figure. Measured across 9,450 account-periods, that drift reaches
--     at most 0.03 and never 0.05 — but it is drift the seeds introduce and
--     this model does not.
--
--  3. **MENA stops being a special case.** Intake resolves MENA's account code
--     with the same 'MENA-' || upper(substr(md5(description), 1, 10))
--     expression `stg_mena_descriptive_tb` uses, so all eleven entities arrive
--     through one path. `Amount_KES` is still emitted for MENA only, because
--     that is the one entity the downstream FX model expects pre-translated —
--     other packs carry a KES column too, and passing it through would change
--     which rate those entities are translated at.
--
--     That other KES column IS passed through, separately, as
--     `Amount_KES_Pack`, for foreign-currency entities only. It is used for
--     exactly one thing: translating an account the map does not yet cover.
--     Such an account has no statement type, so we cannot know whether it
--     belongs at the closing or the average rate -- but the client does, and
--     their own KES column already applied it. Mapped accounts never read it.
--
-- Grain: one row per (entity, period, resolved account code).
-- `intake.tb_snapshot` keeps one row per SOURCE row so that duplicate and
-- blank codes stay visible in the landing table; aggregating to account grain
-- is a reporting concern and happens here.
--
-- Uganda is absent by design — it is equity-accounted and reaches the
-- statements through `stg_uganda_associate`, never the TB union.
-- =============================================================================

with snapshot as (
    select * from {{ source('intake', 'v_tb_snapshot_active') }}
),

aggregated as (
    select
        entity_code                                           as "Company_Name",
        account_code_resolved                                 as "G_L_Account_No",
        max(description)                                      as "Description",
        {{ zamara_finance.year_month_string('period') }}      as period,

        -- The pre-accrual ledger balance, debit-positive. `ledger_amount_local`
        -- is the one derived column the intake schema carries, and it exists so
        -- the awkward rules — a blank Amount with the figure only in the netted
        -- column, and the Dr/Cr split layout — live in exactly one place rather
        -- than being restated here. See tb_intake/core/parser.derive_ledger_amount.
        cast(sum(ledger_amount_local) as numeric(20, 4))      as "Amount",

        -- Pre-translated KES, for MENA only. See note 3 above.
        case when entity_code = 'MENA'
             then cast(sum(amount_kes) as numeric(20, 4))
             else cast(null as numeric(20, 4))
        end                                                   as "Amount_KES",

        -- The pack's own KES column, foreign-currency entities only. Read only
        -- for unmapped accounts (int_account_mapping). See note 3 above.
        case when max(currency) <> '{{ var("group_currency") }}'
             then cast(sum(amount_kes) as numeric(20, 4))
             else cast(null as numeric(20, 4))
        end                                                   as "Amount_KES_Pack"

    from snapshot
    group by entity_code, account_code_resolved, period
)

select
    "Company_Name",
    "G_L_Account_No",
    "Description",
    "Amount",
    "Amount_KES",
    "Amount_KES_Pack",
    period,

    -- Debit/credit split, so the data-quality layer's footing check (C-05) can
    -- read this model with the same expression it uses against the seed route.
    case when "Amount" > 0 then  "Amount" else cast(0 as numeric(20, 4)) end as "Debit_Amount",
    case when "Amount" < 0 then -"Amount" else cast(0 as numeric(20, 4)) end as "Credit_Amount"

from aggregated
