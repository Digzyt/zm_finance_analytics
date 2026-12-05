-- Every monthly reference file covers every trial-balance month once it starts,
-- and no entity loses its computed tax rate from one month to the next
-- (control C-30). Files that stop early fail silently otherwise: no tax, no
-- budget, no accrual. The check lives in dq_test_evaluations so the Data
-- Quality page and this test can never disagree.
--
-- Returns rows that VIOLATE the assertion. Test passes when this query is empty.

select
    entity,
    period,
    description,
    fail_reason
from {{ ref('dq_test_evaluations') }}
where test_id = 'C-30'
  and not passed
order by period desc, entity
