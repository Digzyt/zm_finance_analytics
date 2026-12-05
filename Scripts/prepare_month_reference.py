#!/usr/bin/env python3
"""Prepare a month's FX rates, tax rates and TB accruals for the intake app.

    python Scripts/prepare_month_reference.py --period 2026-11 --pack "C:\\Zarinet\\YTD November 2026 Consolidated Accounts.xlsx"
    python Scripts/prepare_month_reference.py --period 2026-10 --pack "...October..." --check

Writes three CSVs, in the columns the app's Reference data import expects, to
C:\\Zarinet\\<Month>_<year>_reference_data\\ (or --out):

    fx_rate-YYYY-MM.csv     closing and year-to-date average rate for every currency
    tax_rate-YYYY-MM.csv    the entities whose tax the client computes, and the rate
    tb_accrual-YYYY-MM.csv  the month's movement in the client's accrual overlay

Import each on its Reference data screen ("add and update only"), then build.
With --check nothing is written: each file is compared with what the app already
holds for that month, which is how this script was proven on October 2026.

Run it AFTER the month's pack is published in the app: the accruals are read from
the published pack, not the workbook. FX and tax are read from the workbook.
Read-only on the database.

Where each figure comes from
----------------------------
FX rates   The pack's Rates tab: one row per date, a column per currency (KES per
           unit), and an "Average" row. The CLOSING rate is the row dated in the
           month (the latest, if several); AVERAGE is the "Average" row. This is
           what the client's own KES figures use, so it is what ties (C-28). The
           Rates tab has been dated the 1st of the month since August; that is
           reported, not corrected (check S4 in the app, C-19 in the warehouse).
           KES is always 1.
Tax rates  The client computes tax for some entities instead of booking it: a
           "Taxation expense" cell of the form =-SUM(<P&L rows>)*0.3 in the
           'TB Local Currency' or 'KES consolidated TB' sheet. Every such formula
           is found and its column's entity header read, so the list follows the
           pack (it changes month to month: January had Nigeria, Rwanda, ZAMRE and
           ZARIB; October C&P, Rwanda and ZATL).
Accruals   For ZAAC, ZARIB and C&P the pack carries Amount / Accruals / Amount After
           Accruals. The overlay is the residual after-accruals less ledger, per
           account, year to date (see extract_accruals.py for why the residual and
           not the accrual column). The app stores MONTHLY movements, so each row is
           this month's year-to-date overlay less everything already loaded for
           that account; an account loaded before but no longer listed gets a
           "released (no longer listed)" row reversing it.
"""
import argparse
import calendar
import collections
import csv
import datetime as dt
import os
import re
import sys

import openpyxl
import psycopg2

TOL = 0.005

# Rates-tab heading -> currency code (by keyword: the headings are free text)
CCY_WORDS = [('RWF', ('rwanda', 'franc')), ('MWK', ('kwacha', 'malawi')), ('UGX', ('ugx', 'uganda')),
             ('NGN', ('naira', 'nigeria')), ('TZS', ('tanzania', 'tzs')), ('USD', ('usd', 'dollar')),
             ('AED', ('aed', 'dirham'))]
# consolidated-sheet column heading -> entity code
ENTITY_WORDS = [('MALAWI', ('malawi', 'zpal')), ('MENA', ('mena',)), ('NIGERIA', ('nigeria',)),
                ('RWANDA', ('rwanda', 'zaaib')), ('C&P', ('c&p', 'c & p', 'c& p')), ('ZAMRE', ('zamre',)),
                ('ZARIB', ('zarib',)), ('ZAAC', ('zaac',)), ('ZHL', ('zhl',)), ('ZATL', ('zatl', 'tanzania')),
                ('DRC', ('drc',))]
TAX_SHEETS = ('TB Local Currency', 'KES consolidated TB')
TAX_FORMULA = re.compile(r'^=\s*-?\s*SUM\([A-Z]+\d+:[A-Z]+\d+\)\s*\*\s*(0?\.\d+|\d+(?:\.\d+)?\s*%)\s*$', re.I)


def word_match(text, table):
    t = ' '.join(str(text or '').lower().split())
    for code, words in table:
        if any(w in t for w in words):
            return code
    return None


def num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v).replace(',', '').strip())
    except (TypeError, ValueError):
        return None


def as_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v).strip()[:10])
    except ValueError:
        return None


# ---- FX ---------------------------------------------------------------------------

def read_fx(wb, period):
    rows = list(wb['Rates'].iter_rows(values_only=True))
    hdr_i = next((i for i, r in enumerate(rows)
                  if sum(1 for v in r if word_match(v, CCY_WORDS)) >= 5), None)
    if hdr_i is None:
        raise ValueError('Rates tab: no row of currency headings found')
    cols = {j: word_match(v, CCY_WORDS) for j, v in enumerate(rows[hdr_i]) if word_match(v, CCY_WORDS)}
    y, m = map(int, period.split('-'))
    dated, average = [], None
    for r in rows[hdr_i + 1:]:
        d = as_date(r[0]) if r else None
        if d:
            dated.append((d, r))
        elif r and str(r[0] or '').strip().lower().startswith('average'):
            average = r
    in_month = sorted((d, r) for d, r in dated if (d.year, d.month) == (y, m))
    if not in_month:
        raise ValueError(f'Rates tab: no row dated in {period} (latest is {max(d for d, _ in dated)})')
    if average is None:
        raise ValueError('Rates tab: no "Average" row')
    closing_date, closing = in_month[-1]
    notes = []
    month_end = dt.date(y, m, calendar.monthrange(y, m)[1])
    if closing_date != month_end:
        notes.append(f'closing rates are dated {closing_date}, not the month end {month_end} '
                     '(used as the client uses them; check S4 / C-19)')
    out = []
    for rate_type, src, row in (('CLOSING', 'RATES_TAB_CLOSING', closing), ('AVERAGE', 'RATES_TAB_AVERAGE', average)):
        out.append(dict(currency='KES', period=period, rate_type=rate_type, rate_to_kes=1.0, rate_source='CBK'))
        for j, ccy in cols.items():
            v = num(row[j]) if j < len(row) else None
            if v is None or v <= 0:
                raise ValueError(f'Rates tab: no {rate_type.lower()} rate for {ccy}')
            out.append(dict(currency=ccy, period=period, rate_type=rate_type, rate_to_kes=v, rate_source=src))
    order = {'CLOSING': 0, 'AVERAGE': 1}
    out.sort(key=lambda r: (order[r['rate_type']], r['currency']))
    return out, notes


# ---- tax --------------------------------------------------------------------------

def read_tax(path, period):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    found = {}
    for sheet in TAX_SHEETS:
        if sheet not in wb.sheetnames:
            continue
        rows = list(wb[sheet].iter_rows(values_only=True))
        hdr = next((r for r in rows[:15] if sum(1 for v in r if word_match(v, ENTITY_WORDS)) >= 6), None)
        if hdr is None:
            raise ValueError(f'{sheet}: no row of entity headings found')
        for i, r in enumerate(rows, 1):
            for j, v in enumerate(r):
                m = TAX_FORMULA.match(v) if isinstance(v, str) else None
                if not m:
                    continue
                ent = word_match(hdr[j] if j < len(hdr) else None, ENTITY_WORDS)
                if not ent:
                    raise ValueError(f'{sheet} row {i}: tax formula {v!r} in a column with no entity heading')
                raw = m.group(1).replace(' ', '')
                rate = float(raw[:-1]) / 100 if raw.endswith('%') else float(raw)
                found.setdefault(ent, dict(company_name=ent, period=period, tax_rate=rate,
                                           basis='PROFIT_BEFORE_TAX',
                                           source=f'client computes it in {sheet} (row {i})', notes=''))
    wb.close()
    return sorted(found.values(), key=lambda r: r['company_name'])


# ---- accruals ---------------------------------------------------------------------

def connect():
    c = psycopg2.connect(host='34.237.110.36', dbname='finance', user='dylangathia',
                         password=os.environ['PG_PASSWORD'], connect_timeout=30)
    c.set_session(readonly=True)
    return c


def read_accruals(cur, period):
    y, m = map(int, period.split('-'))
    period_end = dt.date(y, m, calendar.monthrange(y, m)[1])
    cur.execute("""select entity_code, account_code_resolved, max(description), max(entity_tab),
                          -- entities without an accrual column leave after-accruals blank: no overlay
                          sum(coalesce(amount_after_accruals_local, ledger_amount_local, 0)
                              - coalesce(ledger_amount_local, 0))
                   from intake.v_tb_snapshot_active where period = %s
                   group by 1, 2""", (period_end,))
    ytd = {(e, a): (d, tab, float(v)) for e, a, d, tab, v in cur.fetchall() if abs(float(v)) > TOL}
    if not ytd:
        cur.execute('select count(*) from intake.v_tb_snapshot_active where period = %s', (period_end,))
        if cur.fetchone()[0] == 0:
            raise ValueError(f'no published pack for {period} in the app: publish it first')
    cur.execute("""select company_name, local_account_no, max(description), sum(accrual_local)
                   from intake.tb_accrual where deleted_at is null and period < %s
                   group by 1, 2""", (period,))
    prior = {(e, a): (d, float(v)) for e, a, d, v in cur.fetchall()}
    # the column label and tab each entity used last, for the listed rows
    cur.execute("""select distinct on (company_name) company_name, client_column, source_tab
                   from intake.tb_accrual
                   where deleted_at is null and period < %s and client_column not like 'released%%'
                   order by company_name, period desc""", (period,))
    label = {e: (col, tab) for e, col, tab in cur.fetchall()}
    out = []
    for (e, a), (d, tab, v) in sorted(ytd.items()):
        mv = v - prior.get((e, a), (None, 0.0))[1]
        if abs(mv) > TOL:
            out.append(dict(company_name=e, period=period, local_account_no=a, description=d,
                            accrual_local=round(mv, 2), client_column=label.get(e, ('Accruals', ''))[0],
                            source_tab=tab or label.get(e, ('', ''))[1]))
    for (e, a), (d, cum) in sorted(prior.items()):
        if (e, a) not in ytd and abs(cum) > TOL:
            out.append(dict(company_name=e, period=period, local_account_no=a, description=d,
                            accrual_local=round(-cum, 2), client_column='released (no longer listed)',
                            source_tab=label.get(e, ('', ''))[1]))
    return out


# ---- check against what the app holds ---------------------------------------------

def compare(name, ours, theirs, key, value):
    ok = True
    o = {key(r): r for r in ours}
    t = {key(r): r for r in theirs}
    for k in sorted(set(o) | set(t)):
        a, b = o.get(k), t.get(k)
        if a is None:
            print(f'  {name}: app has {k} = {value(b)}, not produced here'); ok = False
        elif b is None:
            print(f'  {name}: produced {k} = {value(a)}, not in the app'); ok = False
        elif abs(float(value(a)) - float(value(b))) > max(TOL, 1e-9 * abs(float(value(b)))):
            print(f'  {name}: {k} produced {value(a)} vs app {value(b)}'); ok = False
    print(f'{name}: {"matches the app" if ok else "DIFFERS from the app"} ({len(ours)} rows produced, {len(theirs)} in the app)')
    return ok


def app_rows(cur, table, period, cols):
    cur.execute(f'select {", ".join(cols)} from intake.{table} where deleted_at is null and period = %s', (period,))
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--period', required=True, help='YYYY-MM')
    ap.add_argument('--pack', required=True, help='the month\'s Consolidated Accounts workbook')
    ap.add_argument('--out', help='folder for the CSVs (default C:\\Zarinet\\<Month>_<year>_reference_data)')
    ap.add_argument('--check', action='store_true', help='compare with what the app holds; write nothing')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')

    wb = openpyxl.load_workbook(a.pack, read_only=True, data_only=True)
    fx, notes = read_fx(wb, a.period)
    wb.close()
    tax = read_tax(a.pack, a.period)
    con = connect()
    cur = con.cursor()
    acc = read_accruals(cur, a.period)

    taxes = ', '.join('%s %.0f%%' % (t['company_name'], 100 * t['tax_rate']) for t in tax) or 'none'
    print(f'{a.period}: {len(fx)} FX rows, {len(tax)} computed-tax entities ({taxes}), '
          f'{len(acc)} accrual movements')
    for n in notes:
        print('note: ' + n)
    by_ent = collections.defaultdict(float)
    for r in acc:
        by_ent[r['company_name']] += r['accrual_local']
    for e, v in sorted(by_ent.items()):
        if abs(v) > 1:
            print(f'note: {e} accrual movements net to {v:,.2f}, not nil: check the pack\'s accrual columns')

    if a.check:
        ok = compare('fx_rate', fx, app_rows(cur, 'fx_rate', a.period, ['currency', 'period', 'rate_type', 'rate_to_kes']),
                     lambda r: (r['currency'], r['rate_type']), lambda r: r['rate_to_kes'])
        ok &= compare('tax_rate', tax, app_rows(cur, 'tax_rate', a.period, ['company_name', 'period', 'tax_rate']),
                      lambda r: r['company_name'], lambda r: r['tax_rate'])
        ok &= compare('tb_accrual', acc,
                      app_rows(cur, 'tb_accrual', a.period, ['company_name', 'period', 'local_account_no', 'accrual_local']),
                      lambda r: (r['company_name'], r['local_account_no']), lambda r: r['accrual_local'])
        sys.exit(0 if ok else 1)

    y, m = map(int, a.period.split('-'))
    out = a.out or os.path.join('C:\\Zarinet', f'{calendar.month_name[m]}_{y}_reference_data')
    os.makedirs(out, exist_ok=True)
    for name, rows, fields in (
            ('fx_rate', fx, ['currency', 'period', 'rate_type', 'rate_to_kes', 'rate_source']),
            ('tax_rate', tax, ['company_name', 'period', 'tax_rate', 'basis', 'source', 'notes']),
            ('tb_accrual', acc, ['company_name', 'period', 'local_account_no', 'description',
                                 'accrual_local', 'client_column', 'source_tab'])):
        path = os.path.join(out, f'{name}-{a.period}.csv')
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            for r in rows:
                w.writerow({k: (f'{v:.10f}' if k == 'rate_to_kes' else v) for k, v in r.items()})
        print(f'wrote {path}')
    print('Import each on its Reference data screen in the app ("add and update only"), then build.')


if __name__ == '__main__':
    main()
