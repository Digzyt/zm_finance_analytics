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
        {{ zamara_finance.count_if(zamara_finance.is_false('passed')) }}     as failed,
        coalesce({{ zamara_finance.sum_if('abs(metric_value)', zamara_finance.is_false('passed')) }}, 0) as failed_amount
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
        {{ zamara_finance.bool_expr('c27_n > 0 and c27_failed = 0') }}       as tb_reconciled,
        {{ zamara_finance.bool_expr('c05_failed = 0') }}                     as tb_foots,
        {{ zamara_finance.bool_expr('entities_loaded >= entities_expected') }} as entities_complete,
        {{ zamara_finance.bool_expr('c08_failed = 0') }}                     as accruals_ok,
        {{ zamara_finance.bool_expr('c28_n > 0 and c28_failed = 0') }}       as statements_tie,
        {{ zamara_finance.bool_expr('c29_n > 0 and c29_failed = 0') }}       as categories_tie,
        {{ zamara_finance.bool_expr('c30_failed = 0') }}                     as reference_complete,
        {{ zamara_finance.bool_expr('consol_variance_kes <= 1') }}           as consol_nil
    from flags f
)

select
    period,
    {{ zamara_finance.bool_expr('period = (select max(period) from periods)') }} as is_latest_period,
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
    case when {{ zamara_finance.is_true('tb_reconciled') }} and {{ zamara_finance.is_true('tb_foots') }}
              and {{ zamara_finance.is_true('entities_complete') }} and {{ zamara_finance.is_true('accruals_ok') }}
              and ({{ zamara_finance.is_true('statements_tie') }} or c28_n = 0)
              and {{ zamara_finance.is_true('consol_nil') }}
         then 'OK' else 'REVIEW' end                                         as overall_status,

    {%- set tick  = zamara_finance.unicode_char(10004) -%}
    {%- set cross = zamara_finance.unicode_char(10006) -%}
    {%- set dot   = zamara_finance.unicode_char(183) -%}
    {%- set statements = "case when c28_n = 0 then 'n/a' else "
            ~ dbt.concat(["(c28_n - c28_failed)", "'/'", "c28_n", "' '", zamara_finance.tick_or_cross('statements_tie')])
            ~ " end" -%}
    {%- set reference = "case when " ~ zamara_finance.is_true('reference_complete')
            ~ " then " ~ tick ~ " else "
            ~ dbt.concat([cross, "' ('", "c30_failed", "' gaps)'"]) ~ " end" -%}
    {%- set consol = "case when " ~ zamara_finance.is_true('consol_nil') ~ " then 'nil' else "
            ~ zamara_finance.format_thousands('consol_variance_kes') ~ " end" -%}
    {{ dbt.concat([
         "'TB reconciled '", zamara_finance.tick_or_cross('tb_reconciled'),
         "' '", dot, "' '", "entities_loaded", "'/'", "entities_expected",
         "' entities loaded '", zamara_finance.tick_or_cross('entities_complete'),
         "' '", dot, "' Accruals posted '", zamara_finance.tick_or_cross('accruals_ok'),
         "' '", dot, "' Statements tie '", statements,
         "' '", dot, "' Reference data '", reference,
         "' '", dot, "' Consol variance: '", consol,
         "' '", dot, "' As at '", "period"]) }}                                               as banner_text,

    cast('{{ invocation_id }}' as {{ dbt.type_string() }})                   as run_id,
    cast('{{ run_started_at }}' as {{ zamara_finance.type_timestamptz() }}) as refreshed_at
from status
