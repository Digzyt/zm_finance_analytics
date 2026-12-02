#!/usr/bin/env python3
"""After a build: every dbt test that warns or fails, against the last time it ran.

    python Scripts/build_warnings.py

A test whose failing-row count is unchanged is a known item; one that is NEW or UP
is looked at before anything else (monthly close checklist, step 5). Compares each
test with its own previous run, so a partial build in between does not hide it.
Read-only; reads data_quality.dq_run_log / dq_run_node_log.
"""
import os
import sys

import psycopg2

SQL = """
with runs as (
    select n.node_name, n.failures, l.started_at,
           row_number() over (partition by n.node_name order by l.started_at desc) as rk
    from data_quality.dq_run_node_log n
    join data_quality.dq_run_log l using (run_id)
    where n.resource_type = 'test' and n.status in ('pass', 'warn', 'fail', 'error')
)
select node_name,
       max(failures) filter (where rk = 1)            as latest,
       max(failures) filter (where rk = 2)            as previous,
       max(started_at) filter (where rk = 1)::date    as latest_run,
       max(started_at) filter (where rk = 2)::date    as previous_run
from runs
where rk <= 2
group by node_name
having coalesce(max(failures) filter (where rk = 1), 0) > 0
    or coalesce(max(failures) filter (where rk = 2), 0) > 0
order by node_name
"""


def main():
    c = psycopg2.connect(host='34.237.110.36', dbname='finance', user='dylangathia',
                         password=os.environ['PG_PASSWORD'], connect_timeout=30)
    c.set_session(readonly=True)
    cur = c.cursor()
    cur.execute(SQL)
    rows = cur.fetchall()
    flagged = 0
    print(f'{"test":48} {"latest":>7} {"before":>7}  {"latest run":10}  {"before":10}  verdict')
    for name, latest, prev, lrun, prun in rows:
        latest, prev = latest or 0, prev
        if prev is None:
            verdict = 'NEW' if latest else ''
        elif latest > prev:
            verdict = 'UP'
        elif latest < prev:
            verdict = 'down'
        else:
            verdict = 'same'
        flagged += verdict in ('NEW', 'UP')
        print(f'{name:48} {latest:>7} {"-" if prev is None else prev:>7}  {lrun!s:10}  {prun or "-"!s:10}  {verdict}')
    print(f'\n{flagged} test(s) NEW or UP: look at these first.' if flagged else '\nNothing new or worse.')
    sys.exit(1 if flagged else 0)


if __name__ == '__main__':
    main()
