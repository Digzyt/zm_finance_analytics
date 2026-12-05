-- Our translated trial balance, summed by the client's own categories, must
-- agree to the client's `KES consolidated TB` per entity-period (control C-29).
-- A failure means an account is classified differently from the client — by
-- our map, or because the client reclassified it this month — or a balance is
-- unmapped. The comparison lives in dq_test_evaluations so the Data Quality
-- page and this test can never disagree; this surfaces it in `dbt build`.
--
-- Returns rows that VIOLATE the assertion. Test passes when this query is empty.

select
    entity,
    period,
    description,
    metric_value as difference_kes,
    fail_reason
from {{ ref('dq_test_evaluations') }}
where test_id = 'C-29'
  and not passed
order by period desc, abs(metric_value) desc
