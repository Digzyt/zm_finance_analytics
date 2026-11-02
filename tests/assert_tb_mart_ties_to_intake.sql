-- The TB mart must reproduce the client's own trial balance, after accruals,
-- account by account (control C-27). Every other TB check is internal to one
-- side -- footing, overlay netting, the translation plug -- and none of them
-- can see an overlay that is present in the pack but missing from the model,
-- because an accrual nets to nil. That is how Jul-Sep 2026 went unflagged.
--
-- Returns rows that VIOLATE the assertion. Test passes when this query is empty.
-- Intake route only: the seed route has no client-stated figure to compare to.

{% if var('tb_source', 'seed') == 'intake' %}

with client as (
    select
        entity_code                                                as company_name,
        {{ zamara_finance.year_month_string('period') }}           as period,
        account_code_resolved                                      as local_account_no,
        max(description)                                           as description,
        sum(coalesce(amount_after_accruals_local, ledger_amount_local)) as client_after_accruals
    from {{ source('intake', 'v_tb_snapshot_active') }}
    group by
        entity_code,
        {{ zamara_finance.year_month_string('period') }},
        account_code_resolved
),

model as (
    select
        company_name,
        period,
        local_account_no,
        sum(amount_after_accruals_local)                           as model_after_accruals
    from {{ ref('rpt_subsidiary_tb') }}
    group by company_name, period, local_account_no
)

select
    coalesce(c.company_name, m.company_name)          as company_name,
    coalesce(c.period, m.period)                      as period,
    coalesce(c.local_account_no, m.local_account_no)  as local_account_no,
    c.description,
    c.client_after_accruals,
    m.model_after_accruals,
    coalesce(m.model_after_accruals, 0)
      - coalesce(c.client_after_accruals, 0)          as difference
from client c
full outer join model m
       on m.company_name     = c.company_name
      and m.period           = c.period
      and m.local_account_no = c.local_account_no
where abs(coalesce(m.model_after_accruals, 0)
        - coalesce(c.client_after_accruals, 0)) > 1.0
order by abs(coalesce(m.model_after_accruals, 0)
           - coalesce(c.client_after_accruals, 0)) desc

{% else %}

select 1 as no_client_figure_on_seed_route
where 1 = 0

{% endif %}
