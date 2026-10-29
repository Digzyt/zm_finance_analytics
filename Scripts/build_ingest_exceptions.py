#!/usr/bin/env python3
"""build_ingest_exceptions.py - the monthly trial balance ingest exception workbook.

Run after `reseed_from_packs.py --write` for a new month. It reads only what the
reseed leaves behind, so it needs no database:

    seeds/bronze/gl_entry_* and gl_account_*      balances and account names
    seeds/reference/account_map.csv               mapped or not, effective-dated
    seeds/reference/fx_rate.csv                   closing rate for the KES column
    Scripts/reseed_audit.csv / reseed_recon.csv   code resolution, first-seen, pack tie
    the month's own pack (MENA tab only)          MENA is keyed on description, so
                                                  presence in the pack is read directly

plus two inputs that carry judgement rather than arithmetic:

    --validation  JSON of tb_intake validation results for the month (see below)
    --register    JSON holding the exception register and the Read Me narrative

Usage:
    python Scripts/build_ingest_exceptions.py --period 2026-09 \
        --validation Scripts/out/validation_2026-09.json \
        --register Scripts/ingest_register_2026-09.json

    Omit --register to print the computed figures only (use this to draft the register).

The validation JSON should be produced against the codebook as it stood BEFORE the
month's reseed (rebuild it from the backed-up reseed_audit.csv with
`python -m tb_intake.tools.build_codebook --audit <backup> --out <tmp>`), because the
reseed itself resolves this month's blank codes and would hide the H7 failures the
intake app would have raised on arrival.

KES is translated at the period CLOSING rate for every unmapped account, whatever its
statement, because an unmapped account has no statement yet. It is an exposure
measure, not a reported figure.
"""
import argparse
import collections
import csv
import datetime as dt
import json
import os
import sys

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HERE = os.path.dirname(os.path.abspath(__file__))
DM = os.path.dirname(HERE)
ROOT = os.path.dirname(DM)
BRONZE = os.path.join(DM, 'seeds', 'bronze')
REF = os.path.join(DM, 'seeds', 'reference')
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
import reseed_from_packs as R                      # noqa: E402  ENTITIES, MONTH_FILES, readers
from tb_intake.core.parser import mena_code        # noqa: E402  identical to stg_mena_descriptive_tb

MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
          'September', 'October', 'November', 'December']
NUM = '#,##0.00;\\(#,##0.00\\);\\-'
RATE = '0.0000000000'
NAVY = '1F3864'
F_HEAD = PatternFill('solid', fgColor=NAVY)
F_SECTION = PatternFill('solid', fgColor='F2F5F9')
SEV_FILL = {'Critical': 'F8CBAD', 'High': 'FCE4D6', 'Medium': 'FFF2CC',
            'Low': 'DDEBF7', 'Closed': 'E2EFDA'}


def period_end(p):
    y, m = map(int, p.split('-'))
    return dt.date(y + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1)


def month_name(p):
    return MONTHS[int(p[5:7]) - 1]


def rows(path):
    with open(path, newline='', encoding='utf-8') as fh:
        return list(csv.DictReader(fh))


def num(x):
    try:
        return float(x or 0)
    except ValueError:
        return 0.0


# ------------------------------------------------------------------- the data

def load():
    seed_meta = {seed: (co, cur) for _, (seed, co, cur, _) in R.ENTITIES.items()}
    mov = collections.defaultdict(lambda: collections.defaultdict(float))
    desc, cur_of = {}, {}
    for seed, (co, cur) in seed_meta.items():
        cur_of[co] = cur
        for r in rows(os.path.join(BRONZE, f'gl_entry_{seed}.csv')):
            p = r['Posting_Date'][:7]
            if seed == 'mena':
                code, amt = mena_code(r['Description']), num(r['Net_Debit_Credit'])
            else:
                code, amt = r['G_L_Account_No'], num(r['Amount'])
            mov[(co, code)][p] += amt
            desc[(co, code)] = r['Description'].strip()
        if seed != 'mena':
            for r in rows(os.path.join(BRONZE, f'gl_account_{seed}.csv')):
                key = (co, r['G_L_Account_No'])
                mov[key]                       # touch: in the chart even if never moved
                desc[key] = r['Name'].strip() or desc.get(key, '')
    amap = collections.defaultdict(list)
    for r in rows(os.path.join(REF, 'account_map.csv')):
        amap[(r['company_name'], r['local_account_no'])].append(r)
    fx_rows = rows(os.path.join(REF, 'fx_rate.csv'))
    fx = {(r['currency'], r['period'], r['rate_type']): num(r['rate_to_kes']) for r in fx_rows}
    return dict(mov=mov, desc=desc, cur_of=cur_of, amap=amap, fx=fx, fx_rows=fx_rows,
                audit=rows(os.path.join(HERE, 'reseed_audit.csv')),
                recon=rows(os.path.join(HERE, 'reseed_recon.csv')))


def mapped(D, key, on):
    s = on.isoformat()
    return any(r['effective_from'] <= s <= r['effective_to'] for r in D['amap'].get(key, []))


def balance(D, key, upto):
    return sum(v for p, v in D['mov'][key].items() if p <= upto)


def mena_in_pack(period):
    fname = next(fn for p, _, fn in R.MONTH_FILES if p == period)
    sheets = R.sheet_rows(os.path.join(R.PACKS, fname))
    _, rr = R.read_entity(sheets['MENA TB'])
    return {mena_code(r[1]) for r in rr if r[1]}


def compute(D, period):
    pend = period_end(period)
    periods = sorted({p for m in D['mov'].values() for p in m if p <= period})
    prev = periods[-2] if len(periods) > 1 else None

    first, in_pack, latest = {}, collections.defaultdict(set), {}
    for r in D['audit']:
        key = (r['entity'], r['assigned_code'])
        first[key] = min(first.get(key, '9999'), r['period'])
        in_pack[r['period']].add(key)
        if r['period'] <= period and (key not in latest or r['period'] >= latest[key]['period']):
            latest[key] = r
    mena_now = mena_in_pack(period)
    for key, m in D['mov'].items():
        if key[0] == 'MENA':
            seen = [p for p, v in m.items() if abs(v) > 0.004]
            first[key] = min(seen) if seen else min(m) if m else period
            if key[1] in mena_now:
                in_pack[period].add(key)

    def closing(co, p):
        return D['fx'].get((D['cur_of'][co], p, 'CLOSING'), 0.0)

    reported = set(first)          # accounts a pack has actually carried; the chart seeds also
    unmapped = []                  # hold every legacy alias, which would inflate the backlog
    for key in sorted(D['mov']):
        co, code = key
        if key not in reported or mapped(D, key, pend):
            continue
        fs = first.get(key, '')
        if fs > period:
            continue
        loc = round(balance(D, key, period), 2)
        a = latest.get(key, {})
        unmapped.append(dict(entity=co, code=code, desc=D['desc'].get(key, ''), ccy=D['cur_of'][co],
                             local=loc, kes=round(loc * closing(co, period), 2), first=fs,
                             new=(fs == period), in_pack=(key in in_pack[period]),
                             basis=a.get('basis', 'DESCRIPTION_KEY' if co == 'MENA' else ''),
                             src=a.get('source_code', '')))
    unmapped.sort(key=lambda u: (-abs(u['kes']), u['entity'], u['code']))

    dropped = []
    if prev:
        for key in sorted(in_pack[prev] - in_pack[period]):
            if key[0] == 'MENA':
                continue
            pb = round(balance(D, key, prev), 2)
            dropped.append(dict(entity=key[0], code=key[1], desc=D['desc'].get(key, ''),
                                ccy=D['cur_of'][key[0]], prev=pb, kes=round(pb * closing(key[0], prev), 2),
                                mapped=mapped(D, key, pend)))

    judg = [dict(entity=k[0], code=k[1], src=a['source_code'], desc=a['description'].strip(),
                 basis=a['basis'], first=first.get(k, ''), unmapped=not mapped(D, k, pend), note=a['note'])
            for k, a in sorted(latest.items()) if a.get('review_flag')]

    foot = collections.defaultdict(dict)
    for (co, _), m in D['mov'].items():
        for p in periods:
            foot[co][p] = foot[co].get(p, 0.0) + sum(v for q, v in m.items() if q <= p)

    return dict(period=period, pend=pend, prev=prev, periods=periods, unmapped=unmapped,
                new=[u for u in unmapped if u['new']], dropped=dropped, judg=judg, foot=foot)


def coverage(period):
    found = []
    n, ps = 0, set()
    for _, (seed, *_rest) in R.ENTITIES.items():
        rr = rows(os.path.join(BRONZE, f'gl_entry_{seed}.csv'))
        n += len(rr)
        ps |= {r['Posting_Date'][:7] for r in rr}
    found.append(('gl_entry_* (11 entities)', 'Trial balance movements', n, sorted(ps)))
    for seed, what in [('fx_rate', 'Closing and average rates'), ('tb_accrual', 'Accrual overlay'),
                       ('budget', 'Group budget'), ('budget_subsidiary', 'Subsidiary budget'),
                       ('elimination_journal', 'Consolidation eliminations'),
                       ('tax_rate', 'Computed tax rates')]:
        rr = rows(os.path.join(REF, seed + '.csv'))
        found.append((seed, what, len(rr), sorted({r['period'][:7] for r in rr if r.get('period')})))
    want = [f'{period[:4]}-{m:02d}' for m in range(1, int(period[5:]) + 1)]
    return [(s, w, c, pp[0] if pp else '', pp[-1] if pp else '', 'Yes' if period in pp else 'No',
             ', '.join(p for p in want if p not in pp)) for s, w, c, pp in found]


# --------------------------------------------------------------- the workbook

def title(ws, text, sub, widths):
    ws['A1'] = text
    ws['A1'].font = Font(name='Arial', size=14, bold=True, color=NAVY)
    ws['A2'] = sub
    ws['A2'].font = Font(name='Arial', size=9, italic=True, color='595959')
    for col, w in widths.items():
        ws.column_dimensions[col].width = w


def header(ws, r, labels, freeze=True):
    for i, lab in enumerate(labels, 1):
        c = ws.cell(r, i, lab)
        c.font = Font(name='Arial', bold=True, color='FFFFFF', size=10)
        c.fill = F_HEAD
        c.alignment = Alignment(vertical='center', wrap_text=True)
    if freeze:
        ws.freeze_panes = ws.cell(r + 1, 1)
        ws.auto_filter.ref = f'A{r}:{get_column_letter(len(labels))}{r}'


def body(ws, r0, data, num_cols=(), rate_cols=(), wrap_cols=()):
    for i, row in enumerate(data):
        for j, v in enumerate(row, 1):
            c = ws.cell(r0 + i, j, v)
            c.font = Font(name='Arial', size=10)
            if j in num_cols:
                c.number_format = NUM
            if j in rate_cols:
                c.number_format = RATE
            if j in wrap_cols:
                c.alignment = Alignment(wrap_text=True, vertical='top')
    return r0 + len(data)


def build(D, C, cov, val, reg, out):
    P, M = C['period'], month_name(C['period'])
    PM = month_name(C['prev'])
    wb = openpyxl.Workbook()
    rm = wb.active
    rm.title = 'Read Me'
    last_u = 4 + len(C['unmapped'])
    last_r = 4 + len(reg['items'])
    U = "'Unmapped Accounts'"

    # ---- Exceptions
    ws = wb.create_sheet('Exceptions')
    title(ws, f'{M} {P[:4]} ingest - exception register',
          f'One row per exception raised by the {M} reseed. Severity and control IDs follow the '
          'Reconciliation Control Matrix (governance pack sheet 11). Values are KES.',
          {'A': 9, 'B': 10, 'C': 9, 'D': 9, 'E': 14, 'F': 72, 'G': 17, 'H': 50, 'I': 16})
    header(ws, 4, ['ID', 'Severity', 'Control', 'Status', 'Entity', 'Exception', 'Value (KES)',
                   'Action required', 'Owner'])
    for i, it in enumerate(reg['items']):
        r = 5 + i
        closed = it['status'] == 'Closed'
        vals = [it['id'], it['severity'], it['control'], it['status'], it['entity'], it['exception'],
                it.get('value'), it['action'], it['owner']]
        for j, v in enumerate(vals, 1):
            c = ws.cell(r, j, v)
            c.font = Font(name='Arial', size=10, color='7F7F7F' if closed else '000000')
            c.alignment = Alignment(wrap_text=True, vertical='top')
            if j == 7:
                c.number_format = NUM
        ws.cell(r, 2).fill = PatternFill('solid', fgColor=SEV_FILL['Closed' if closed else it['severity']])

    # ---- Unmapped Summary
    ws = wb.create_sheet('Unmapped Summary')
    title(ws, f'Unmapped accounts as at {M} {P[:4]}  -  control C-20',
          'Formulas over the Unmapped Accounts tab. Unmapped is not the same as missing value: a nil account '
          'contributes nothing to a statement line. Abs KES measures exposure; Net KES is the signed sum.',
          {'A': 26, 'B': 11, 'C': 13, 'D': 20, 'E': 20, 'F': 13})
    header(ws, 4, ['Cohort (first seen)', 'Accounts', 'With balance', 'Abs KES', 'Net KES'], freeze=False)
    fps = sorted({u['first'] for u in C['unmapped']})
    h2 = f'{P[:4]}-07'
    early = [p for p in fps if p < h2]
    cohorts = []
    if early:
        cohorts.append((f'{month_name(early[0])[:3]}-{month_name(early[-1])[:3]} (carried)', early[0], early[-1]))
    cohorts += [(month_name(p) + (' (new)' if p == P else ' (carried)'), p, p) for p in fps if p >= h2]
    r = 5
    for lab, a, b in cohorts:
        crit = f'{U}!$H$5:$H${last_u},">={a}",{U}!$H$5:$H${last_u},"<={b}"'
        body(ws, r, [[lab, f'=COUNTIFS({crit})', f'=COUNTIFS({crit},{U}!$G$5:$G${last_u},">0.004")',
                      f'=SUMIFS({U}!$G$5:$G${last_u},{crit})', f'=SUMIFS({U}!$F$5:$F${last_u},{crit})']],
             num_cols=(4, 5))
        r += 1
    body(ws, r, [['TOTAL'] + [f'=SUM({c}5:{c}{r-1})' for c in 'BCDE']], num_cols=(4, 5))
    for j in range(1, 6):
        ws.cell(r, j).font = Font(name='Arial', size=10, bold=True)
    r += 3
    ws.cell(r - 1, 1, 'By entity').font = Font(name='Arial', bold=True, color=NAVY)
    header(ws, r, ['Entity', 'Accounts', 'With balance', 'Abs KES', 'Net KES', f'New in {M}'], freeze=False)
    ents = sorted({u['entity'] for u in C['unmapped']})
    data = []
    for co in ents:
        crit = f'{U}!$A$5:$A${last_u},"{co}"'
        data.append([co, f'=COUNTIFS({crit})', f'=COUNTIFS({crit},{U}!$G$5:$G${last_u},">0.004")',
                     f'=SUMIFS({U}!$G$5:$G${last_u},{crit})', f'=SUMIFS({U}!$F$5:$F${last_u},{crit})',
                     f'=COUNTIFS({crit},{U}!$I$5:$I${last_u},"Yes")'])
    end = body(ws, r + 1, data, num_cols=(4, 5))
    body(ws, end, [['TOTAL'] + [f'=SUM({c}{r+1}:{c}{end-1})' for c in 'BCDEF']], num_cols=(4, 5))
    for j in range(1, 7):
        ws.cell(end, j).font = Font(name='Arial', size=10, bold=True)

    # ---- New Accounts
    ws = wb.create_sheet('New Accounts')
    title(ws, f'Accounts appearing for the first time in {M} {P[:4]}',
          'None of these carry an account_map row, so none of them reach SCI or SFP. They are visible only in '
          f'rpt_subsidiary_tb. Ranked by absolute KES at the {M} closing rate.',
          {'A': 11, 'B': 26, 'C': 34, 'D': 6, 'E': 18, 'F': 18, 'G': 16, 'H': 22})
    header(ws, 4, ['Entity', 'Account code', 'Description', 'Ccy', 'YTD local', 'YTD KES', 'Source code',
                   'Resolution basis'])
    body(ws, 5, [[u['entity'], u['code'], u['desc'], u['ccy'], u['local'], u['kes'],
                  u['src'] or ('(description)' if u['entity'] == 'MENA' else '(blank)'), u['basis']]
                 for u in C['new']], num_cols=(5, 6))

    # ---- Unmapped Accounts
    ws = wb.create_sheet('Unmapped Accounts')
    title(ws, f'All accounts unmapped as at {M} {P[:4]}',
          f'Every account in the seeded chart with no effective account_map row at {C["pend"]}, nil balances '
          f'included. "New in {M}" separates this month\'s additions from the carried backlog; "In {M} pack" '
          'shows whether the client still reports the account. KES at the closing rate.',
          {'A': 11, 'B': 26, 'C': 34, 'D': 6, 'E': 18, 'F': 18, 'G': 16, 'H': 11, 'I': 12, 'J': 12, 'K': 24})
    header(ws, 4, ['Entity', 'Account code', 'Description', 'Ccy', 'YTD local', 'YTD KES', 'Abs KES',
                   'First seen', f'New in {M}', f'In {M} pack', 'Resolution basis'])
    end = body(ws, 5, [[u['entity'], u['code'], u['desc'], u['ccy'], u['local'], u['kes'], f'=ABS(F{5+i})',
                        u['first'], 'Yes' if u['new'] else 'No', 'Yes' if u['in_pack'] else 'No', u['basis']]
                       for i, u in enumerate(C['unmapped'])], num_cols=(5, 6, 7))
    ws.cell(end, 1, 'TOTAL').font = Font(name='Arial', size=10, bold=True)
    c = ws.cell(end, 7, f'=SUM(G5:G{end-1})')
    c.number_format, c.font = NUM, Font(name='Arial', size=10, bold=True)
    ws.cell(end, 9, f'=COUNTIF(I5:I{end-1},"Yes")').font = Font(name='Arial', size=10, bold=True)
    ws.cell(end + 2, 1, 'Abs KES is used for the total because unmapped balances carry both signs; it measures '
                        'exposure, not a net position.').font = Font(name='Arial', size=9, italic=True)

    # ---- Dropped Accounts
    ws = wb.create_sheet('Dropped Accounts')
    title(ws, f'Accounts in the {PM} pack that are absent from {M}  -  control C-03',
          'The reseed books each as a movement reversing its whole balance to nil: correct if the account really '
          'closed, wrong if the row was simply left out of the pack. MENA is keyed on description and not assessed here.',
          {'A': 11, 'B': 26, 'C': 34, 'D': 6, 'E': 20, 'F': 20, 'G': 10})
    header(ws, 4, ['Entity', 'Account code', 'Description', 'Ccy', f'{PM} YTD local', f'{PM} YTD KES', 'Mapped'])
    body(ws, 5, [[d['entity'], d['code'], d['desc'], d['ccy'], d['prev'], d['kes'], 'Yes' if d['mapped'] else 'No']
                 for d in C['dropped']], num_cols=(5, 6))

    # ---- Validation
    ws = wb.create_sheet('Validation')
    title(ws, f'Intake validation of the {M} pack  -  as it would have been on arrival',
          'tb_intake checks H1-H9 (hard: the app refuses the pack) and S1-S9 (soft: lands with a warning), run '
          f'against the codebook as it stood before the {M} reseed, with {PM} as the prior month. Failures only.',
          {'A': 8, 'B': 9, 'C': 7, 'D': 10, 'E': 120})
    cnt = collections.Counter((v['severity'], v['status']) for v in val)
    ws['A3'] = (f"Hard: {cnt[('hard', 'fail')]} fail, {cnt[('hard', 'pass')]} pass, {cnt[('hard', 'na')]} n/a.    "
                f"Soft: {cnt[('soft', 'fail')]} fail, {cnt[('soft', 'pass')]} pass, {cnt[('soft', 'na')]} n/a.")
    ws['A3'].font = Font(name='Arial', size=10, bold=True)
    header(ws, 4, ['Check', 'Control', 'Tier', 'Entity', 'Finding'])
    fails = sorted((v for v in val if v['status'] == 'fail'),
                   key=lambda v: (v['severity'] != 'hard', v['check_id'], v['entity'] or ''))
    body(ws, 5, [[v['check_id'], v['control_id'], v['severity'].title(), v['entity'] or 'Pack', v['message']]
                 for v in fails], wrap_cols=(5,))

    # ---- TB Footing
    ws = wb.create_sheet('TB Footing')
    title(ws, 'Trial balance footing by entity and period  -  control C-05',
          "Sum of every account's YTD balance in the entity's own functional currency. Should be nil. "
          "Sub-unit values are rounding in the client's own pack.", {'A': 11, 'B': 6})
    header(ws, 4, ['Entity', 'Ccy'] + C['periods'])
    for j in range(3, 3 + len(C['periods'])):
        ws.column_dimensions[get_column_letter(j)].width = 16
    body(ws, 5, [[co, D['cur_of'][co]] + [round(C['foot'][co].get(p, 0.0), 2) for p in C['periods']]
                 for co in sorted(C['foot'])], num_cols=range(3, 3 + len(C['periods'])))
    ws.freeze_panes = 'C5'

    # ---- Pack Reconciliation
    ws = wb.create_sheet('Pack Reconciliation')
    recon = D['recon']
    title(ws, 'Seed vs pack, every entity and period  -  control C-01',
          f"The rebuilt seed's cumulative balance against the pack's own stated YTD, per account. "
          f"{len(recon)} entity-periods.", {'A': 11, 'B': 10, 'C': 16, 'D': 14, 'E': 20, 'F': 22, 'G': 16, 'H': 15})
    keys = list(recon[0].keys())
    header(ws, 4, [k.replace('_', ' ').title() for k in keys])
    body(ws, 5, [[r[k] if k in ('entity', 'period') else num(r[k]) for k in keys] for r in recon],
         num_cols=(5, 6, 7))

    # ---- Seed Coverage
    ws = wb.create_sheet('Seed Coverage')
    title(ws, f'Which seeds actually reach {M}',
          f'The trial balance and FX seeds are current to {M}. The overlay seeds are not.',
          {'A': 26, 'B': 30, 'C': 9, 'D': 13, 'E': 13, 'F': 15, 'G': 60})
    header(ws, 4, ['Seed', 'What it carries', 'Rows', 'First period', 'Last period', f'Covers {M}?',
                   'Periods missing'])
    body(ws, 5, [list(c) for c in cov], wrap_cols=(7,))

    # ---- Code Resolution
    ws = wb.create_sheet('Code Resolution')
    title(ws, 'Accounts whose code was assigned by judgement  -  control C-04',
          "Where the loader could not take the pack's own account code at face value. Each is a point at which a "
          'client-side change could silently re-route a balance.',
          {'A': 11, 'B': 24, 'C': 14, 'D': 30, 'E': 22, 'F': 11, 'G': 18, 'H': 66})
    header(ws, 4, ['Entity', 'Assigned code', 'Source code', 'Description', 'Basis', 'First seen',
                   f'Still unmapped at {M[:3]}', 'Why it needed a decision'])
    body(ws, 5, [[j['entity'], j['code'], j['src'], j['desc'], j['basis'], j['first'],
                  'Yes' if j['unmapped'] else 'No', j['note']] for j in C['judg']], wrap_cols=(8,))

    # ---- FX
    ws = wb.create_sheet(f'FX {M}')
    title(ws, f'{M} {P[:4]} exchange rates loaded',
          f"Read from the {M} pack's own Rates tab. Policy is SFP at closing and SCI at the period average.",
          {'A': 11, 'B': 10, 'C': 12, 'D': 22, 'E': 24})
    header(ws, 4, ['Currency', 'Period', 'Rate type', 'Rate to KES', 'Source'])
    body(ws, 5, sorted([[r['currency'], r['period'], r['rate_type'], num(r['rate_to_kes']), r['rate_source']]
                        for r in D['fx_rows'] if r['period'] == P]), rate_cols=(4,))

    # ---- Read Me (formulas point at the tabs above)
    rm.column_dimensions['A'].width = 32
    rm.column_dimensions['B'].width = 104
    rm['A1'] = f'{M} {P[:4]} trial balance ingest  -  exception summary'
    rm['A1'].font = Font(name='Arial', size=14, bold=True, color=NAVY)
    rm['A2'] = 'Qivolabs / Zamara Group  -  Phase 1 Finance Reporting Modernization'
    rm['A2'].font = Font(name='Arial', size=10, italic=True, color='595959')
    fname = next(fn for p, _, fn in R.MONTH_FILES if p == P)
    E = 'Exceptions'
    money_rows = set()
    sections = [
        ('WHAT THIS IS', [
            ('Source pack', f'Finance Templates\\2026 TBs\\Consolidated Accounts\\{fname}'),
            ('Loaded by', f'datamodel/Scripts/reseed_from_packs.py, re-run over January to {M} {P[:4]}'),
            ('Built by', 'datamodel/Scripts/build_ingest_exceptions.py - re-runnable, every tab computed'),
            ('Prepared', reg['prepared']),
            ('Covers', reg['covers'])]),
        ('WHAT PASSED', [tuple(x) for x in reg['passed']]),
        ('WHAT DID NOT', [
            ('Open exceptions', f'=COUNTIF({E}!D5:D{last_r},"Open")'),
            ('Of which critical', f'=COUNTIFS({E}!B5:B{last_r},"Critical",{E}!D5:D{last_r},"Open")'),
            (f'Accounts new in {M}', f'=COUNTIF({U}!I5:I{last_u},"Yes")'),
            ('Accounts unmapped in total', f'=COUNTA({U}!A5:A{last_u})'),
            ('  of which carrying a balance', f'=COUNTIF({U}!G5:G{last_u},">0.004")'),
            ('Unmapped exposure, abs KES', f'=SUM({U}!G5:G{last_u})'),
            (f'  of which new in {M}, abs KES', f'=SUMIF({U}!I5:I{last_u},"Yes",{U}!G5:G{last_u})')]),
        ('HOW TO READ IT', [
            ('Exceptions', 'The register. Start here. Closed rows are greyed and kept so resolved items are not re-raised.'),
            ('Unmapped Summary', 'Unmapped accounts by cohort (when first seen) and by entity.'),
            ('New Accounts', f'The {len(C["new"])} accounts first seen in {M}, ranked by KES. All need account_map rows.'),
            ('Unmapped Accounts', f'Everything unmapped as at {M}, new and carried, nil balances included.'),
            ('Dropped Accounts', f'Accounts in the {PM} pack missing from {M} (control C-03).'),
            ('Validation', 'What the intake app would have said on arrival: every failing hard and soft check.'),
            ('TB Footing', 'Control C-05 by entity and period.'),
            ('Pack Reconciliation', "Control C-01. Seed cumulative against the pack's stated YTD."),
            ('Seed Coverage', f'Which seeds reach {M} and which stop earlier.'),
            ('Code Resolution', f'Control C-04. The {len(C["judg"])} accounts whose code was assigned by judgement.'),
            (f'FX {M}', 'The rates loaded for the month.')]),
        (f'BEFORE {M.upper()} IS REPORTED', [(str(i + 1), t) for i, t in enumerate(reg['todo'])]),
    ]
    r = 4
    for head, items in sections:
        for col in (1, 2):
            rm.cell(r, col).fill = F_SECTION
        rm.cell(r, 1, head).font = Font(name='Arial', bold=True, color=NAVY)
        r += 1
        for a, b in items:
            rm.cell(r, 1, a).font = Font(name='Arial', size=10, bold=True)
            c = rm.cell(r, 2, b)
            c.font = Font(name='Arial', size=10)
            c.alignment = Alignment(wrap_text=True, vertical='top', horizontal='left')
            if 'KES' in a:
                c.number_format = NUM
            r += 1
        r += 1
    rm.cell(r, 1, 'Figures under WHAT DID NOT are formulas reading the detail tabs, so they stay true if a row is '
                  'added or a status changed.').font = Font(name='Arial', size=9, italic=True)
    wb.save(out)


def summary(C, cov):
    u = C['unmapped']
    print(f"unmapped {len(u)} | with balance {sum(abs(x['kes']) > 0.004 for x in u)} | "
          f"abs KES {sum(abs(x['kes']) for x in u):,.2f}")
    coh = collections.defaultdict(lambda: [0, 0, 0.0, 0.0])
    for x in u:
        b = coh[x['first'] if x['first'] >= C['period'][:4] + '-07' else 'Jan-Jun']
        b[0] += 1
        b[1] += abs(x['kes']) > 0.004
        b[2] += abs(x['kes'])
        b[3] += x['kes']
    for k in sorted(coh):
        print(f'  cohort {k:8} n={coh[k][0]:3} bal={coh[k][1]:3} abs={coh[k][2]:>18,.2f} net={coh[k][3]:>18,.2f}')
    print('  by entity', dict(collections.Counter(x['entity'] for x in u)))
    print('new', len(C['new']))
    for x in C['new']:
        print(f"   {x['entity']:8} {x['code']:24} {x['desc'][:34]:34} {x['ccy']} {x['local']:>18,.2f} "
              f"{x['kes']:>18,.2f} {x['basis']}")
    print('top 20 unmapped by abs KES')
    for x in u[:20]:
        print(f"   {x['entity']:8} {x['code']:24} {x['desc'][:34]:34} {x['kes']:>18,.2f} {x['first']} "
              f"{'pack' if x['in_pack'] else 'NOT-IN-PACK'}")
    print('dropped', [(d['entity'], d['code'], d['desc'], d['prev'], d['kes'], d['mapped']) for d in C['dropped']])
    print('judgement', len(C['judg']), '| still unmapped', sum(j['unmapped'] for j in C['judg']))
    for co, m in sorted(C['foot'].items()):
        bad = {p: round(v, 2) for p, v in m.items() if abs(v) > 1}
        if bad:
            print('  foot', co, bad)
    for c in cov:
        print('  cov', c)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--period', required=True)
    ap.add_argument('--validation', required=True)
    ap.add_argument('--register', help='omit to print the computed figures only')
    ap.add_argument('--out')
    a = ap.parse_args()
    D = load()
    C = compute(D, a.period)
    cov = coverage(a.period)
    if not a.register:
        summary(C, cov)
        return
    with open(a.validation) as fh:
        val = json.load(fh)
    with open(a.register, encoding='utf-8') as fh:
        reg = json.load(fh)
    out = a.out or os.path.join(ROOT, 'Internal',
                                f'Phase1_{month_name(a.period)}_{a.period[:4]}_Ingest_Exceptions.xlsx')
    build(D, C, cov, val, reg, out)
    print('wrote', out)


if __name__ == '__main__':
    main()
