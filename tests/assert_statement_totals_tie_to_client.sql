-- Every SCI and SFP control total we publish must agree to the client's own
-- statement (control C-28): Total Income, Total Expenses, PBT, PAT, Total
-- Assets, Total equity and Total Equity and Liabilities, per entity-period.
-- The comparison itself lives in dq_test_evaluations so the Data Quality page
-- and this test can never disagree; this surfaces it in `dbt build`.
--
-- Returns rows that VIOLATE the assertion. Test passes when this query is empty.

select
    entity,
    period,
    description,
    metric_value as difference_kes,
    fail_reason
from {{ ref('dq_test_evaluations') }}
where test_id = 'C-28'
  and not passed
order by abs(metric_value) desc
