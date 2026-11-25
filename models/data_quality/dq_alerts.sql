{{
  config(
    materialized = 'table',
    tags = ['data_quality', 'dq', 'alerts']
  )
}}

-- =============================================================================
-- dq_alerts — what changed in the data quality checks since the previous build,
-- and who should hear about it. One row per changed check unit per recipient.
-- Scripts/send_dq_alerts.py reads it and sends one summary per recipient.
--
-- alert_status, comparing the latest build with the BASELINE: the last build
-- whose alerts were actually sent (data_quality.dq_alert_sent, written by
-- send_dq_alerts.py --send). Comparing with merely the previous build would let
-- a manual or selector build in between turn a new failure into "ongoing", so it
-- would never be sent (review on PR #5). Until the first real send, the baseline
-- is the previous build.
--   new       fails now, did not fail at the baseline
--   worsened  failed both times, and the gap grew by more than its tolerance
--   ongoing   failed both times, no worse
--   resolved  failed at the baseline, passes now
--   baseline  there is no earlier build to compare with (the first build after
--             this model is deployed); nothing is sent for it
--
-- triggers_alert is true for new and worsened only: those are what send a
-- summary. Resolved items and still-open High items ride along in a summary
-- someone is already getting, so a build with no new problems sends nothing.
--
-- The facts behind each failure (the account behind a gap, the category it
-- pairs with, the unmapped accounts) come from dq_failure_context, so the
-- summary can say what is wrong, why, and what to do.
--
-- Routing comes from the dq_alert_routing seed: a recipient matches on entity
-- ('*' for any), block ('*' for any) and a minimum severity. cc_email is copied
-- on that recipient's summary (blank for none; several separated by ';'). A changed unit
-- that no route matches keeps a null recipient, and the not_null test on
-- recipient_email flags it so a gap in the routing table is seen.
-- =============================================================================

with runs as (
    select
        run_id,
        built_at,
        row_number() over (order by built_at desc, run_id) as run_rank
    from {{ ref('dq_alert_runs') }}
),

{% set alert_sent = adapter.get_relation(database=target.database,
                                         schema='data_quality', identifier='dq_alert_sent') %}
latest_run   as (select run_id, built_at from runs where run_rank = 1),

-- the baseline: the latest earlier build whose alerts were sent, or the
-- previous build if nothing has been sent yet
{% if alert_sent is not none %}
sent_runs as (select distinct run_id from {{ alert_sent }} where mode = 'sent'),
{% endif %}
baseline_candidates as (
    select
        r.run_id,
        r.built_at,
        row_number() over (order by r.built_at desc, r.run_id) as rk
    from runs r
    where r.run_rank > 1
    {% if alert_sent is not none %}
      and (r.run_id in (select run_id from sent_runs)
           or not exists (select 1 from sent_runs s join runs x on x.run_id = s.run_id where x.run_rank > 1))
    {% endif %}
),
previous_run as (select run_id, built_at from baseline_candidates where rk = 1),

latest   as (select * from {{ ref('dq_failure_history') }} where run_id in (select run_id from latest_run)),
previous as (select * from {{ ref('dq_failure_history') }} where run_id in (select run_id from previous_run)),

compared as (
    select
        coalesce(l.test_id,  p.test_id)                                as test_id,
        coalesce(l.unit_key, p.unit_key)                               as unit_key,
        coalesce(l.unit_type, p.unit_type)                             as unit_type,
        coalesce(l.period,   p.period)                                 as period,
        coalesce(l.entity,   p.entity)                                 as entity,
        coalesce(l.block,    p.block)                                  as block,
        coalesce(l.severity, p.severity)                               as severity,
        l.metric_value                                                 as metric_value,
        p.metric_value                                                 as previous_metric_value,
        l.threshold                                                    as threshold,
        coalesce(l.fail_reason, p.fail_reason)                         as fail_reason,
        case
            when not exists (select 1 from previous_run)               then 'baseline'
            when p.unit_key is null                                    then 'new'
            when l.unit_key is null                                    then 'resolved'
            when abs(l.metric_value) - abs(p.metric_value)
                 > greatest(abs(coalesce(l.threshold, 0)), 0.01)       then 'worsened'
            else 'ongoing'
        end                                                            as alert_status
    from latest l
    full outer join previous p
           on p.test_id  = l.test_id
          and p.unit_key = l.unit_key
),

severity_rank as (
    select 'High' as severity, 3 as rnk
    union all select 'Medium', 2
    union all select 'Low', 1
),

routes as (
    select r.*, s.rnk as min_rank
    from {{ ref('dq_alert_routing') }} r
    join severity_rank s on s.severity = r.min_severity
    where r.active
)

select
    (select run_id   from latest_run)                                  as run_id,
    (select built_at from latest_run)                                  as built_at,
    (select run_id   from previous_run)                                as previous_run_id,
    (select built_at from previous_run)                                as previous_built_at,

    c.alert_status,
    c.alert_status in ('new', 'worsened')                              as triggers_alert,

    r.route_id,
    r.recipient_name,
    r.recipient_email,
    r.cc_email,
    r.role                                                            as recipient_role,
    r.entity                                                          as route_entity,
    r.block                                                           as route_block,

    c.test_id,
    c.block,
    k.title,
    c.severity,
    c.period,
    c.entity,
    c.unit_type,
    c.unit_key,
    c.metric_value,
    c.previous_metric_value,
    c.threshold,
    c.fail_reason,
    k.plain_english,
    k.if_it_fails,
    k.owner_preparer                                                   as action_owner,

    -- the facts behind the failure (latest build only; a resolved unit has none)
    coalesce(x.issue_key, replace(c.unit_key, c.period, ''))          as issue_key,
    x.amount_kes,
    x.category,
    x.partner_category,
    coalesce(x.is_secondary, false)                                    as is_secondary,
    x.partner_line_count,
    x.partner_line_label,
    x.category_line_count,
    x.account_no,
    x.account_description,
    x.account_line_label,
    x.account_kes,
    coalesce(x.account_exact, false)                                   as account_exact,
    x.account_local,
    x.functional_ccy,
    x.unmapped_count,
    x.unmapped_kes,
    x.unmapped_accounts,
    x.linked_unmapped_kes,
    x.earnings_currency,
    x.earnings_top_lines

from compared c
left join {{ ref('dq_failure_context') }} x
       on x.test_id  = c.test_id
      and x.unit_key = c.unit_key
-- a severity outside High / Medium / Low ranks as High, so it is never dropped
left join severity_rank s
       on s.severity = c.severity
left join routes r
       on (r.entity = '*' or r.entity = c.entity)
      and (r.block  = '*' or r.block  = c.block)
      and coalesce(s.rnk, 3) >= r.min_rank
left join {{ ref('dq_test_catalog') }} k
       on k.test_id = c.test_id
