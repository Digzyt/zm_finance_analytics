{{
  config(
    materialized = 'table',
    tags = ['data_quality', 'dq']
  )
}}

-- =============================================================================
-- dq_status_banner - one row per reporting period: the state of the data behind
-- every page, for the thin strip the dashboard review (item 52) asks for:
--
--   TB reconciled [ok] | 11/11 entities loaded [ok] | Accruals posted [ok] |
--   Statements tie 77/77 [ok] | Consol variance: nil | As at 2026-09
--
-- Every flag is read from dq_test_evaluations, so the banner and the Data
-- Quality page can never disagree:
--   TB reconciled     C-27  our TB reproduces the client's TB, account by account
--   TB foots          C-05  each entity's TB nets to nil in its own currency
--   Entities loaded   entities with TB rows vs the active, consolidated entities
--   Accruals posted   C-08  the accrual overlay nets to nil
--   Statements tie    C-28  SCI / SFP totals agree to the client's statements
--   Categories tie    C-29  TB category totals agree to the client's TB
--   Reference data    C-30  budget, eliminations, debtors, tax rates cover the month
--   Consol variance   C-11  sum of the imbalances on elimination journals
--
-- run_id / refreshed_at identify the build that produced the row; the full
-- history of builds is in data_quality.dq_run_log (see macros/log_run_results).
-- "Prepared by / Reviewed by" is a sign-off, not data, and is left to the report.
-- =============================================================================

with evaluations as (
    select * from {{ ref('dq_test_evaluations') }}
),

periods as (
    select period, count(distinct company_name) as entities_loaded
    from {{ ref('int_tb_with_accruals') }}
    group by period
),

expected as (
    -- Uganda is equity-accounted: it has no trial balance in the pack.
    select count(*) as entities_expected
    from {{ ref('stg_entity') }}
    where consolidation_method <> 'Equity'
),

by_test as (
    select
        period,
        test_id,
        count(*)                                                             as n,
        count(*) filter (where not passed)                                   as failed,
        coalesce(sum(abs(metric_value)) filter (where not passed), 0)        as failed_amount
    from evaluations
    group by period, test_id
),

flags as (
    select
        p.period,
        p.entities_loaded,
        x.entities_expected,
        {% for t in ['C-27', 'C-05', 'C-08', 'C-28', 'C-29', 'C-30', 'C-20'] %}
        coalesce(max(case when b.test_id = '{{ t }}' then b.n end), 0)       as {{ t | replace('-', '') | lower }}_n,
        coalesce(max(case when b.test_id = '{{ t }}' then b.failed end), 0)  as {{ t | replace('-', '') | lower }}_failed,
        {% endfor %}
        coalesce(max(case when b.test_id = 'C-11' then b.failed_amount end), 0) as consol_variance_kes
    from periods p
    cross join expected x
    left join by_test b
           on b.period = p.period
    group by p.period, p.entities_loaded, x.entities_expected
),

status as (
    select
        f.*,
        c27_n > 0 and c27_failed = 0                                        as tb_reconciled,
        c05_failed = 0                                                       as tb_foots,
        entities_loaded >= entities_expected                                 as entities_complete,
        c08_failed = 0                                                       as accruals_ok,
        c28_n > 0 and c28_failed = 0                                         as statements_tie,
        c29_n > 0 and c29_failed = 0                                         as categories_tie,
        c30_failed = 0                                                       as reference_complete,
        consol_variance_kes <= 1                                             as consol_nil
    from flags f
)

select
    period,
    period = (select max(period) from periods)                               as is_latest_period,
    entities_expected,
    entities_loaded,
    tb_reconciled,
    tb_foots,
    entities_complete,
    accruals_ok,
    statements_tie,
    c28_n - c28_failed                                                       as statement_totals_tied,
    c28_n                                                                    as statement_totals_checked,
    categories_tie,
    c29_failed                                                               as categories_off,
    reference_complete,
    c30_failed                                                               as reference_gaps,
    c20_failed                                                               as unmapped_balances,
    cast(round(consol_variance_kes, 2) as numeric(20, 2))                    as consol_variance_kes,
    case when tb_reconciled and tb_foots and entities_complete and accruals_ok
              and (statements_tie or c28_n = 0) and consol_nil
         then 'OK' else 'REVIEW' end                                         as overall_status,

    'TB reconciled ' || case when tb_reconciled then chr(10004) else chr(10006) end
    || ' ' || chr(183) || ' ' || entities_loaded || '/' || entities_expected || ' entities loaded '
             || case when entities_complete then chr(10004) else chr(10006) end
    || ' ' || chr(183) || ' Accruals posted ' || case when accruals_ok then chr(10004) else chr(10006) end
    || ' ' || chr(183) || ' Statements tie '
             || case when c28_n = 0 then 'n/a'
                     else (c28_n - c28_failed) || '/' || c28_n || ' '
                          || case when statements_tie then chr(10004) else chr(10006) end end
    || ' ' || chr(183) || ' Reference data ' || case when reference_complete then chr(10004)
                                    else chr(10006) || ' (' || c30_failed || ' gaps)' end
    || ' ' || chr(183) || ' Consol variance: ' || case when consol_nil then 'nil'
                                      else to_char(consol_variance_kes, 'FM999,999,999,990') end
    || ' ' || chr(183) || ' As at ' || period                                                 as banner_text,

    cast('{{ invocation_id }}' as {{ dbt.type_string() }})                   as run_id,
    cast('{{ run_started_at }}' as timestamp with time zone)                 as refreshed_at
from status
