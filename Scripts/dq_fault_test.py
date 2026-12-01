#!/usr/bin/env python3
"""Prove every automated data-quality check can fail: break its input on purpose
and confirm it raises the break. Read-only: nothing is written anywhere.

    dbt compile --target finance_pg --select dq_test_evaluations
    python Scripts/dq_fault_test.py            # every fault
    python Scripts/dq_fault_test.py C-18 C-21  # just these checks

How it works
------------
dq_test_evaluations compiles to one SELECT with a CTE per check. For each fault
this script takes that compiled SQL, puts a broken copy of ONE input relation in
a CTE at the top (`fault_src`), points the check at it instead of the real
table, and counts the check's failing units. It runs the same query with no
fault first. A check passes the test when the fault raises its failing count.

Every fault lives inside a single read-only query, so the warehouse is never
changed; the breaks exist only for the length of that query.

The faults are aimed at units that pass today (mostly ZAAC, which reports in
KES and ties, in the latest period; Nigeria for C-31, where ZAAC's debtors do not
tie), so a check that cannot fail shows up as "not detected". If a targeted
unit starts failing for real, move its fault to one that passes. A check whose input has no rows for the targeted unit is
reported as "fault not applied" rather than passed.

Needs PG_PASSWORD; host, database and user as in the dbt profile.
"""
import glob
import os
import re
import sys
import time

import psycopg2

COMPILED = 'target/compiled/zamara_finance/models/data_quality/dq_test_evaluations.sql'
DB = '"finance"'
P = '2026-10'            # replaced at run time by the latest TB period


def rel(schema, name):
    return f'{DB}."{schema}"."{name}"'


# (test_id, relation, kind, spec, what the fault is)
#   kind 'set'  : spec = (where, {column: expression})  -- change values on matching rows
#        'drop' : spec = where                          -- remove matching rows
#        'add'  : spec = (where, {column: expression})  -- add ONE copy of a matching row, changed
FAULTS = [
    ('C-01', rel('staging', 'stg_app_check_results'), 'set',
     ("check_id = 'H8' and period = '{P}'", {'status': "'fail'", 'message': "'fault test'"}),
     "the app's period check (H8) fails for the latest pack"),
    ('C-02', rel('staging', 'stg_app_check_results'), 'set',
     ("check_id = 'H4' and entity = 'ZAAC' and period = '{P}'", {'status': "'fail'", 'message': "'fault test'"}),
     "the app's column check (H4) fails for ZAAC"),
    ('C-04', rel('staging', 'stg_app_check_results'), 'set',
     ("check_id = 'H6' and entity = 'ZAAC' and period = '{P}'", {'status': "'fail'", 'message': "'fault test'"}),
     "the app's duplicate-code check (H6) fails for ZAAC"),
    ('C-05', rel('staging', 'stg_tb_snapshot'), 'set',
     ("\"Company_Name\" = 'ZAAC' and period = '{P}'", {'"Debit_Amount"': '"Debit_Amount" + 1000'}),
     'ZAAC TB debits raised by 1,000 a line, so it no longer foots'),
    ('C-08', rel('staging', 'stg_tb_accrual'), 'set',
     ("company_name = 'ZAAC'", {'accrual_local': 'accrual_local + 1000'}),
     'ZAAC accrual overlay no longer nets to nil'),
    ('C-11', rel('staging', 'stg_elimination_journal'), 'set',
     ("period = (select max(period) from {R})", {'debit_kes': 'coalesce(debit_kes, 0) + 1000'}),
     'latest elimination journals: debits raised by 1,000'),
    ('C-12', rel('staging', 'stg_budget_subsidiary'), 'set',
     ("company_name = 'ZAAC' and period = '{P}'", {'amount_budget_kes': 'amount_budget_kes + 1000000'}),
     'ZAAC subsidiary budget raised by 1m a line, so it no longer rolls up to the group'),
    ('C-17', rel('subsidiary', 'rpt_subsidiary_tb'), 'add',
     ("company_name = 'ZAAC' and period = '{P}'", {'company_name': "'UGANDA'"}),
     'an Uganda row slips into the TB union'),
    ('C-18', rel('staging', 'stg_fx_rate'), 'drop',
     "currency = 'USD' and period = '{P}' and rate_type = 'CLOSING'",
     'the USD closing rate for the latest period is missing'),
    ('C-20', rel('subsidiary', 'rpt_subsidiary_tb'), 'set',
     ("company_name = 'ZAAC' and period = '{P}' and abs(amount_after_accruals_local) > 1",
      {'statement_line_code': 'cast(null as text)'}),
     'ZAAC accounts with balances lose their mapping'),
    ('C-21', rel('staging', 'stg_account_map'), 'add',
     ("company_name = 'ZAAC'", {'statement_line_code': "'fault_line'"}),
     'a second, overlapping mapping for a ZAAC account'),
    ('C-22', rel('intermediate', 'int_translation_reserve_plug'), 'set',
     ("company_name = 'DRC' and period = '{P}'", {'unmapped_kes': 'coalesce(unmapped_kes, 0) + 1000000'}),
     'DRC translation difference hides an unmapped 1m'),
    ('C-25', rel('staging', 'stg_report_line_map'), 'add',
     ("company_name = 'ZAAC'", {'local_account_no': "'FAULT-ORPHAN'"}),
     'a Group P&L map row for an account the account map does not know'),
    ('C-27', rel('subsidiary', 'rpt_subsidiary_tb'), 'set',
     ("company_name = 'ZAAC' and period = '{P}'",
      {'amount_after_accruals_local': 'amount_after_accruals_local + 1000'}),
     'ZAAC TB mart drifts 1,000 a line from the client TB'),
    ('C-28', rel('staging', 'stg_client_statement_totals'), 'set',
     ("company_name = 'ZAAC' and period = '{P}'", {'client_value': 'client_value + 1000000'}),
     "ZAAC client statement totals differ from ours by 1m"),
    ('C-29', rel('staging', 'stg_client_tb_categories'), 'set',
     ("company_name = 'ZAAC' and period = '{P}'", {'client_kes': 'client_kes + 1000000'}),
     'ZAAC client TB category totals differ from ours by 1m'),
    ('C-30', rel('staging', 'stg_budget'), 'drop',
     "period = '{P}'",
     'no group budget for the latest period'),
    ('C-31', rel('subsidiary', 'rpt_debtor_analysis'), 'set',
     ("company_name = 'NIGERIA' and period = '{P}'", {'total_kes': 'total_kes * 2'}),
     'Nigeria debtor listing doubled, so it no longer ties to TB receivables'),
    ('C-32', rel('subsidiary', 'rpt_subsidiary_tb'), 'add',
     ("company_name = 'ZAAC' and period = '{P}'", {'local_account_no': "'FAULT-NEW'"}),
     'a new ZAAC account appears this month'),
    ('C-33', rel('intake', 'account_map'), 'set',
     ("mapping_id = (select min(mapping_id) from {R})", {'updated_at': 'now()', 'updated_by': "'fault test'"}),
     'a mapping is changed after the last build'),
    ('C-34', rel('subsidiary', 'rpt_earnings_tb_recon'), 'set',
     ("company_name = 'ZAAC' and period = '{P}'", {'listing_month_local': 'listing_month_local + 1000000'}),
     'ZAAC earnings listing 1m above TB income'),
]


def connect():
    c = psycopg2.connect(host='34.237.110.36', dbname='finance', user='dylangathia',
                         password=os.environ['PG_PASSWORD'], connect_timeout=30)
    c.set_session(readonly=True)
    return c


def columns(cur, relation):
    schema, name = [p.strip('"') for p in relation.split('.')[1:]]
    cur.execute("""select column_name from information_schema.columns
                   where table_schema = %s and table_name = %s order by ordinal_position""",
                (schema, name))
    cols = [r[0] for r in cur.fetchall()]
    if not cols:
        raise ValueError(f'{relation}: no columns (does it exist?)')
    return cols


def quote(col):
    return col if col.startswith('"') else f'"{col}"'


def broken(cur, relation, kind, spec, period):
    """SQL for a broken copy of `relation`, and the WHERE that selects the rows it touches."""
    cols = columns(cur, relation)
    fill = lambda s: s.replace('{P}', period).replace('{R}', relation)
    if kind == 'drop':
        where = fill(spec)
        return f'select * from {relation} where not ({where})', where
    where, changes = spec
    where = fill(where)
    changes = {quote(k): fill(v) for k, v in changes.items()}
    if kind == 'set':
        sel = ', '.join(f'case when {where} then {changes[quote(c)]} else {quote(c)} end as {quote(c)}'
                        if quote(c) in changes else quote(c) for c in cols)
        return f'select {sel} from {relation}', where
    sel = ', '.join(f'{changes[quote(c)]} as {quote(c)}' if quote(c) in changes else quote(c) for c in cols)
    return (f'select * from {relation} union all '
            f'(select {sel} from {relation} where {where} limit 1)'), where


def main():
    only = set(sys.argv[1:])
    path = glob.glob(COMPILED)
    if not path:
        sys.exit('compile first: dbt compile --target finance_pg --select dq_test_evaluations')
    sql = open(path[0], encoding='utf-8').read().replace('\r\n', '\n')
    cut = sql.rfind('\nselect * from c05')
    start = re.search(r'^with\b', sql, re.M)    # the header comments come first
    if cut < 0 or not start:
        sys.exit('unexpected compiled shape: no "with ... select * from c05"')
    body, union = sql[start.end():cut], sql[cut:]

    con = connect()
    cur = con.cursor()
    cur.execute('select max(period) from "finance"."subsidiary"."rpt_subsidiary_tb"')
    period = cur.fetchone()[0]

    def failing(test_id, fault=None):
        prefix, rest = 'with ', body + union
        if fault:
            relation, kind, spec = fault
            src, _ = broken(cur, relation, kind, spec, period)
            if relation not in rest:
                raise ValueError(f'{relation} is not read by dq_test_evaluations')
            rest = rest.replace(relation, 'fault_src')
            prefix = f'with fault_src as ({src}),\n'
        q = (f'{prefix}{rest.replace(chr(10) + "select * from c05", chr(10) + "select * from (select * from c05", 1)}'
             f") u where test_id = '{test_id}'")
        q = f'select count(*) filter (where not passed), count(*) from ({q}) x'
        cur.execute(q)                          # no parameters: the SQL contains literal %
        return cur.fetchone()

    print(f'Fault test against the latest period {period}, read-only.\n')
    print(f'{"check":6} {"before":>12} {"with fault":>12}  result')
    results = []
    for test_id, relation, kind, spec, what in FAULTS:
        if only and test_id not in only:
            continue
        t0 = time.time()
        try:
            src, where = broken(cur, relation, kind, spec, period)
            cur.execute(f'select count(*) from {relation} where {where}' if kind != 'add' else
                        f'select count(*) from ({src}) z')
            touched = cur.fetchone()[0]
            if kind != 'add' and touched == 0:
                verdict, b, f = 'FAULT NOT APPLIED (no rows matched)', None, None
            else:
                b = failing(test_id)
                f = failing(test_id, (relation, kind, spec))
                verdict = 'detected' if f[0] > b[0] else 'NOT DETECTED'
        except Exception as e:                  # report and carry on with the next check
            con.rollback()
            verdict, b, f = f'ERROR: {str(e).splitlines()[0][:120]}', None, None
        fmt = lambda x: f'{x[0]}/{x[1]}' if x else '-'
        print(f'{test_id:6} {fmt(b):>12} {fmt(f):>12}  {verdict}  ({what}; {time.time() - t0:.0f}s)')
        results.append((test_id, verdict))
    bad = [t for t, v in results if v != 'detected']
    print(f'\n{len(results) - len(bad)} of {len(results)} checks detected their fault.'
          + (f' Look at: {", ".join(bad)}' if bad else ''))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
