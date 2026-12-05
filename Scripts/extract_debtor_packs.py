#!/usr/bin/env python3
"""Load the monthly group debtors pack into the debtor_analysis seed.

    python Scripts/extract_debtor_packs.py --period 2026-08 --pack "<August pack>.xlsx"
    python Scripts/extract_debtor_packs.py --period 2026-08 --pack "<August pack>.xlsx" --write
    dbt seed --select debtor_analysis --full-refresh && dbt build --selector after_debtors

Source
------
`ZAMARA CONSOLIDATED GROUP <Month> <Year> Debtors.xlsx`, the pack Finance
circulates each month: one sheet per entity, each in that entity's own layout.
This script reads the entity sheets directly, so a month loads without anyone
re-keying it into Debtors_Master_Data_Template.xlsx (the route July took, see
extract_debtor_analysis.py). The `Debtors Summary` sheet is read only to
compare against; it is a KES roll-up typed or linked by hand, and it is not
always linked to the entity sheets (see Checks).

Output
------
Rows in the same shape as the template route: one row per client, in the
entity's FUNCTIONAL currency, with the ageing in the eleven seed buckets.
Rows for --period are replaced; every other period in the seed is kept, so the
script can be re-run for a month without duplicating it.

Ageing buckets
--------------
Each entity ages on its own buckets (ZAAC 121-210 / 211-365, Malawi and
Tanzania 30-day steps to "120 Plus", Uganda 30-day steps, ZAMRE 91-180 ...).
Every pack bucket is parsed to its day range and lands in the seed bucket that
holds its FIRST day: "121 - 210 days" -> 121-180, "120 Plus" -> 121-180,
"Over 365 days" -> 1-2 years. Nothing is split or invented, so per client the
buckets still sum to the stated total; the finer seed bands are only as fine
as the entity's own ageing. "Current" and "30 Days" both land in 0-30.
Unaged amounts (ZAMRE "TBA" / "Unknown") stay in the total only, which the
staging model already tolerates (age_bucket_sum <> total).

Collections: every "Collections ..." / "collected" column of a sheet is summed
into collections_1st_10th, which the marts read as collected to date. ZARIB
keeps its own Collections 1st-10th, DP 1st-10th and O/S Balance columns.

Not loaded
----------
- MENA: the sheet is dated "As of" a month other than --period (both the
  August and September 2026 packs carry the 31 May sheet). Loaded only when
  its date matches.
- ZARIB Finance and toa: commission receivable at debit-note level, not a
  client ageing, and not part of the template route.
- Sheet1..SheetN, Aging Risk Analysis and the Collection Target sheets:
  working copies and derived views of the sheets above.

Checks (printed; --write refuses to run if a client sum fails its sheet total)
------
1. Per entity, the client rows sum to the sheet's own local-currency total row.
   Known exception: Malawi, whose total row in the September 2026 pack picks
   up only the Current and 30 Days columns. The client rows are kept and the
   difference is reported, not forced.
2. Per entity, our total next to the Debtors Summary figure (KES), for review.
"""
import argparse
import calendar
import collections
import csv
import datetime
import os
import re
import sys

import openpyxl

_HERE = os.path.dirname(os.path.abspath(__file__))
DATAMODEL = os.path.dirname(_HERE)
SEED = os.path.join(DATAMODEL, 'seeds', 'reference', 'debtor_analysis.csv')

FIELDS = ['period', 'company_name', 'reporting_date', 'department_unit',
          'division_name', 'client_name', 'client_id', 'currency',
          'premium_tran_bc', 'premium_os_bc',
          'age_0_30', 'age_31_60', 'age_61_90', 'age_91_120', 'age_121_180',
          'age_181_240', 'age_241_300', 'age_301_365', 'age_1_2y', 'age_2_3y',
          'age_gt_3y', 'total', 'collections_1st_10th', 'dp_1st_10th',
          'os_balance']

# seed bucket -> its first and last day
SEED_BUCKETS = [('age_0_30', 0, 30), ('age_31_60', 31, 60), ('age_61_90', 61, 90),
                ('age_91_120', 91, 120), ('age_121_180', 121, 180),
                ('age_181_240', 181, 240), ('age_241_300', 241, 300),
                ('age_301_365', 301, 365), ('age_1_2y', 366, 730),
                ('age_2_3y', 731, 1095), ('age_gt_3y', 1096, 10 ** 6)]

# entity -> sheet names (first one present wins) and how the sheet is read.
#   layout   'template' : ZARIB, the template's own headers
#            'zaac'     : client rows under account managers, department subtotals
#            'generic'  : name column + bucket columns + total
#   name_hdr header of the client-name column ('' = the first column)
#   local_total  label of the sheet's local-currency grand total row
#            (None = the last row with no name and a total)
ENTITIES = {
    'ZAAC':    dict(sheets=['ZAAC Debtors'], layout='zaac', ccy='KES'),
    'ZARIB':   dict(sheets=['ZARIB General', 'ZARIB Medical', 'ZARIB Life',
                            'ZARIB IPMI', 'ZARIB Special Project'],
                    layout='template', ccy='KES', all_sheets=True),
    'ZAMRE':   dict(sheets=['ZAMRE Debtors', 'ZAMRE'], layout='generic',
                    name_hdr='Cedant', ccy='KES', local_total=None),
    'MALAWI':  dict(sheets=['Malawi Debtors'], layout='generic', name_hdr='',
                    ccy='MWK', local_total=r'^TOTAL DEBTORS-Kwacha'),
    'DRC':     dict(sheets=['DRC Debtors'], layout='generic', name_hdr='Client',
                    ccy='USD', local_total=r'^TOTAL USD'),
    'NIGERIA': dict(sheets=['Nigeria Debtors'], layout='generic', name_hdr='Client',
                    ccy='NGN', local_total=r'^TOTAL-Naira'),
    'RWANDA':  dict(sheets=['Rwanda Debtors'], layout='generic', name_hdr='Account',
                    ccy='RWF', local_total=r'^TOTAL-Rwandese'),
    'UGANDA':  dict(sheets=['Uganda Debtors'], layout='generic', name_hdr='Details',
                    ccy='UGX', local_total=r'^TOTAL-UGX'),
    'ZATL':    dict(sheets=['Tanzania Debtors'], layout='generic', name_hdr='',
                    ccy='TZS', local_total=r'^TOTAL DEBTORS- ?TZs'),
    'MENA':    dict(sheets=['MENA'], layout='mena', ccy='AED'),
}

# From October 2026 Finance sends "Trade and Other Receivables as at <Month>
# <Year>.xlsx" instead: one sheet per entity under new names, a summary in each
# entity's own currency ('Receivables - Foreign Currency'), and several sheets
# carrying a second block below the first (ZAMRE premiums receivable, Malawi's
# previous month) that `stop_at` cuts off. The pack is recognised by its summary
# sheet. Sheets with no client listing (C&P, ZHL, MENA) are simply absent.
#   stop_at  regex on the first cell of a row: stop reading the sheet there
ENTITIES_RECEIVABLES = {
    'ZAAC':    dict(sheets=['ZAAC'], layout='zaac', ccy='KES'),
    'ZARIB':   dict(sheets=['ZARIB'], layout='generic', name_hdr='Client Name',
                    ccy='KES', local_total=None),
    'ZAMRE':   dict(sheets=['ZAM Re'], layout='generic', name_hdr='Cedant',
                    ccy='KES', local_total=None, stop_at=r'^Premiums? Receivable'),
    'MALAWI':  dict(sheets=['Malawi'], layout='generic', name_hdr='',
                    ccy='MWK', local_total=None, stop_at=r'^ZPAL - (?!October)',
                    first_blank_total=True),   # a stray September total follows it
    'DRC':     dict(sheets=['DRC'], layout='generic', name_hdr='Client',
                    ccy='USD', local_total=r'^TOTAL$'),
    'NIGERIA': dict(sheets=['Nigeria'], layout='generic', name_hdr='Client',
                    ccy='NGN', local_total=None),
    'RWANDA':  dict(sheets=['Rwanda'], layout='generic', name_hdr='Account',
                    ccy='RWF', local_total=r'^TOTAL$'),
    'UGANDA':  dict(sheets=['Uganda'], layout='generic', name_hdr='Name',
                    ccy='UGX', local_total=r'^TOTAL$'),
    'ZATL':    dict(sheets=['Tanzania', 'Tanzania '], layout='generic', name_hdr='',
                    ccy='TZS', local_total=r'^TOTAL DEBTORS- ?TZs'),
}
RECEIVABLES_SUMMARY = 'Receivables - Foreign Currency'
# that summary's column heading -> entity
RECEIVABLES_SUMMARY_ENTITY = {'ZARIB': 'ZARIB', 'ZAAC': 'ZAAC', 'ZAMRE': 'ZAMRE',
                              'MENA': 'MENA', 'ZCAN': 'NIGERIA', 'ZATL': 'ZATL',
                              'ZAAIB': 'RWANDA', 'DRC': 'DRC', 'ZPAL': 'MALAWI',
                              'Uganda': 'UGANDA'}

# Debtors Summary row label -> entity, for the side-by-side check
SUMMARY_ENTITY = {'Total ZAAC': 'ZAAC', 'Total ZARIB': 'ZARIB', 'Total ZAMRE': 'ZAMRE',
                  'Malawi': 'MALAWI', 'DRC': 'DRC', 'Nigeria': 'NIGERIA',
                  'Rwanda': 'RWANDA', 'Tanzania': 'ZATL', 'Uganda': 'UGANDA',
                  'MENA': 'MENA'}

# A name that is a subtotal, total, rate or note, never a client. Deliberately
# explicit: "Total E&P UGANDA" (Uganda) and "TotalEnegies" (Nigeria) are clients.
NOT_A_CLIENT = re.compile(
    r'^(total$|total for |total[- ](kes|ksh|usd|ugx|naira|rwandese)|total debtors'
    r'|total acturial|total actuarial|target$|rate$|balance total)', re.I)
ZAAC_DEPARTMENTS = {'c&a debtors': 'C&A', 'total acturial debtors': 'Actuarial',
                    'total actuarial debtors': 'Actuarial', 'retail': 'Retail',
                    'zfrf debtors': 'ZFRF', 'saas': 'SAAS',
                    # October 2026 format: the label sits in the Name column
                    'consultating & advisory': 'C&A', 'consulting & advisory': 'C&A'}
# ZAAC headings that are a department of their own: the client's C&A subtotal
# that follows them leaves them out (checked against the subtotal on every run).
ZAAC_OWN_DEPARTMENT = {'zamara regional hr summit': 'HR Summit'}


def text(v):
    if v is None:
        return ''
    return str(v).replace('\xa0', ' ').replace('\n', ' ').strip()


def num(v):
    """-> float, 0.0 for '-', None for blank or non-numeric."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = text(v).replace(',', '')
    if s in ('', 'null', 'Null', 'NULL'):
        return None
    if s == '-':
        return 0.0
    try:
        return float(s)
    except ValueError:
        return None


def bucket_range(header):
    """Pack ageing header -> (first_day, last_day), 'unaged', or None."""
    h = text(header).lower().replace('days_', '').replace('days', '').replace('day', '')
    h = h.replace('–', '-').strip()
    if h in ('tba', 'unknown'):
        return 'unaged'
    if h == 'current':
        return (0, 0)
    m = re.fullmatch(r'(\d+)\s*-\s*(\d+)', h)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    m = re.fullmatch(r'(\d+)\s*-\s*(\d+)\s*years?', h)
    if m:
        return (365 * int(m.group(1)) + 1, 365 * int(m.group(2)))
    m = re.fullmatch(r'(?:>|over|above-?)\s*(\d+)\s*(years?)?', h)
    if m:
        n = int(m.group(1)) * (365 if m.group(2) else 1)
        return (n + 1, 10 ** 6)
    m = re.fullmatch(r'(\d+)\s*(\+|plus)', h)
    if m:
        return (int(m.group(1)) + 1, 10 ** 6)
    m = re.fullmatch(r'(\d+)', h)           # "30 Days", "60 Days": the 30 days up to it
    if m:
        n = int(m.group(1))
        return (max(n - 29, 1), n)
    return None


def seed_bucket(rng):
    lo = rng[0]
    # "90-120 Days" (Rwanda), "120-180 Days" (DRC): a range that starts on the
    # last day of a band is the band after it, as the client's summary reads it
    if lo > 0 and any(lo == b for _, _, b in SEED_BUCKETS):
        lo += 1
    for col, a, b in SEED_BUCKETS:
        if a <= lo <= b:
            return col
    raise ValueError(rng)


def read_sheet(ws):
    return [list(r) for r in ws.iter_rows(values_only=True)]


def find_header(rows, min_buckets=3, must=None):
    """First row with ageing headings (and, if given, a cell reading `must`):
    the October 2026 sheets put a summary table above the client listing."""
    for i, r in enumerate(rows[:30]):
        if sum(1 for c in r if isinstance(bucket_range(c), tuple)) >= min_buckets \
                and (not must or must in [text(c) for c in r]):
            return i
    raise ValueError('no ageing header row found')


def columns(header):
    """Header row -> (bucket cols, unaged cols, total col, collection cols, os col)."""
    buckets, unaged, coll = {}, [], []
    total = os_col = None
    for j, c in enumerate(header):
        h = text(c).lower()
        rng = bucket_range(c)
        if rng == 'unaged':
            unaged.append(j)
        elif isinstance(rng, tuple):
            buckets[j] = seed_bucket(rng)
        elif total is None and re.match(r'^total( due| outstanding| comm|$)', h):
            total = j
        elif (h.startswith('collection') or h == 'collected') \
                and 'target' not in h and '%' not in h:
            coll.append(j)
        elif h == 'o/s balance' and os_col is None:
            os_col = j
    return buckets, unaged, total, coll, os_col


def blank_row():
    return {k: None for k in FIELDS}


def amounts(r, row, buckets, unaged, total, coll, os_col):
    """Fill bucket/total/collection fields; -> True if the row carries any amount."""
    seen = False
    for col, _, _ in SEED_BUCKETS:
        r[col] = 0.0
    for j, col in buckets.items():
        v = num(row[j]) if j < len(row) else None
        if v is not None:
            r[col] += v
            seen = seen or v != 0
    unaged_amt = sum(num(row[j]) or 0.0 for j in unaged if j < len(row))
    t = num(row[total]) if total is not None and total < len(row) else None
    if t is None:
        t = sum(r[c] for c, _, _ in SEED_BUCKETS) + unaged_amt
    r['total'] = t
    seen = seen or bool(t) or bool(unaged_amt)
    c = [num(row[j]) for j in coll if j < len(row)]
    c = [x for x in c if x is not None]
    r['collections_1st_10th'] = sum(c) if c else None
    if os_col is not None and os_col < len(row):
        r['os_balance'] = num(row[os_col])
    return seen


def parse_generic(rows, cfg):
    name_hdr = cfg.get('name_hdr', '')
    hi = find_header(rows, must=name_hdr or None)
    header = rows[hi]
    buckets, unaged, total, coll, os_col = columns(header)
    name_col = 0 if name_hdr == '' else [text(c) for c in header].index(name_hdr)
    out, section, sheet_total = [], None, None
    pattern = cfg.get('local_total')
    stop = cfg.get('stop_at')
    last_blank_total = None
    for row in rows[hi + 1:]:
        row = row + [None] * (len(header) - len(row))
        if stop and re.match(stop, text(row[0]), re.I):
            break
        name = text(row[name_col])
        if pattern and re.match(pattern, name, re.I):
            sheet_total = num(row[total])
            continue
        if not name:
            t = num(row[total]) if total is not None else None
            if t is not None and not (cfg.get('first_blank_total') and
                                      last_blank_total is not None):
                last_blank_total = t
            continue
        if NOT_A_CLIENT.match(name) or num(name) is not None or name.startswith('⚠'):
            continue
        r = blank_row()
        if not amounts(r, row, buckets, unaged, total, coll, os_col):
            if all(num(row[j]) is None for j in list(buckets) + [total] if j is not None):
                section = name.title()            # a heading such as "OTHER DEBTORS"
            continue
        r['client_name'] = name
        r['department_unit'] = section
        out.append(r)
    if pattern is None:
        sheet_total = last_blank_total
    return out, sheet_total


def parse_template(rows):
    """ZARIB sheets: the template's own headers."""
    header = [text(c) for c in rows[0]]
    idx = {h: j for j, h in enumerate(header)}
    buckets, unaged, total, _, os_col = columns(rows[0])
    out = []
    grand = None
    for row in rows[1:]:
        row = row + [None] * (len(header) - len(row))
        name = text(row[idx['Client Name']])
        if not name:
            t = num(row[total])
            if t is not None:
                grand = t                         # the last blank row is the sheet total
            continue
        r = blank_row()
        amounts(r, row, buckets, unaged, total, [], os_col)
        r['client_name'] = name
        r['client_id'] = text(row[idx['Client ID']]) or None
        r['currency'] = text(row[idx['Currency']]) or None
        r['premium_tran_bc'] = num(row[idx['Premium Tran BC']])
        r['premium_os_bc'] = num(row[idx['Premium OS BC']])
        for h, f in (('Collections 1st-10th', 'collections_1st_10th'),
                     ('Collections', 'collections_1st_10th'),
                     ('DP 1st-10th', 'dp_1st_10th'), ('DP 1st -10th', 'dp_1st_10th')):
            if h in idx and r[f] is None:
                r[f] = num(row[idx[h]])
        dept = idx.get('Departmant Name', idx.get('Department Name'))
        r['department_unit'] = text(row[dept]) or None if dept is not None else None
        if 'Division Name' in idx:
            r['division_name'] = text(row[idx['Division Name']]) or None
        out.append(r)
    return out, grand


def parse_zaac(rows, notes):
    """Client rows (numeric No. + name + amounts) under account-manager headings,
    closed by a department subtotal (C&A Debtors, Total Acturial debtors, ...).
    Each department's client rows are checked against its subtotal row."""
    hi = find_header(rows)
    header = rows[hi]
    buckets, unaged, total, coll, os_col = columns(header)
    out, pending, manager, grand = [], [], None, None
    for row in rows[hi + 1:]:
        row = row + [None] * (len(header) - len(row))
        no, name = text(row[0]), text(row[1])
        dept = ZAAC_DEPARTMENTS.get(no.lower()) or \
            (ZAAC_DEPARTMENTS.get(name.lower()) if not no else None)
        if dept:
            mine = [r for r in pending if r['department_unit'] is None]
            for r in mine:
                r['department_unit'] = dept
            got, stated = sum(r['total'] for r in mine), num(row[total])
            if stated is not None and abs(got - stated) > 1:
                notes.append(f'ZAAC {dept}: client rows {got:,.2f} vs the sheet\'s '
                             f'subtotal {stated:,.2f}')
            out.extend(pending)
            pending = []
            continue
        if not no and not name:
            t = num(row[total])
            if t is not None:
                grand = t
            continue
        if no.lower().startswith('total') or not name:
            continue
        r = blank_row()
        if not amounts(r, row, buckets, unaged, total, coll, os_col):
            manager = name                        # account-manager heading
            continue
        r['client_name'] = name
        r['client_id'] = no if num(no) is not None else None
        r['division_name'] = manager
        r['department_unit'] = ZAAC_OWN_DEPARTMENT.get((manager or '').lower())
        pending.append(r)
    out.extend(pending)                           # anything after the last subtotal
    return out, grand


def parse_mena(rows, period):
    title = text(rows[0][0])
    m = re.search(r'As of (\d{1,2} \w+ \d{4})', title)
    as_of = datetime.datetime.strptime(m.group(1), '%d %B %Y') if m else None
    if not as_of or as_of.strftime('%Y-%m') != period:
        return None, f'sheet is dated {m.group(1) if m else "?"}, not {period}'
    hi = 1
    buckets, unaged, total, coll, os_col = columns(rows[hi])
    out, grand = [], None
    for row in rows[hi + 1:]:                     # the first (AED) block only
        if text(row[0]) == 'customer_id':
            break
        name = text(row[1]) if len(row) > 1 else ''
        if not name:
            if out and total is not None and num(row[total]) is not None:
                grand = num(row[total])
                break
            continue
        r = blank_row()
        amounts(r, row, buckets, unaged, total, coll, os_col)
        r['client_name'], r['client_id'] = name, text(row[0]) or None
        out.append(r)
    return (out, grand), None


def read_receivables_summary(wb):
    """October 2026 format: the Total row of the local-currency summary."""
    rows = read_sheet(wb[RECEIVABLES_SUMMARY])
    hdr = next(r for r in rows if text(r[0]) == 'Country')
    tot = next(r for r in rows if text(r[0]) == 'Total')
    return {RECEIVABLES_SUMMARY_ENTITY[text(h)]: num(tot[j])
            for j, h in enumerate(hdr) if text(h) in RECEIVABLES_SUMMARY_ENTITY
            and j < len(tot)}


def read_summary(wb):
    if RECEIVABLES_SUMMARY in wb.sheetnames:
        return read_receivables_summary(wb)
    if 'Debtors Summary' not in wb.sheetnames:
        return {}
    rows = read_sheet(wb['Debtors Summary'])
    hdr = [text(c) for c in rows[1]]
    t = hdr.index('Total')
    res = {}
    for r in rows[2:]:
        e = SUMMARY_ENTITY.get(text(r[0]))
        if e and len(r) > t:
            res[e] = num(r[t])
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--pack', required=True, help='the month\'s group debtors workbook')
    ap.add_argument('--period', required=True, help='YYYY-MM the pack is for')
    ap.add_argument('--seed', default=SEED)
    ap.add_argument('--write', action='store_true')
    a = ap.parse_args()

    y, mth = map(int, a.period.split('-'))
    reporting_date = datetime.date(y, mth, calendar.monthrange(y, mth)[1]).isoformat()

    wb = openpyxl.load_workbook(a.pack, read_only=True, data_only=True)
    summary = read_summary(wb)
    new_format = RECEIVABLES_SUMMARY in wb.sheetnames
    entities = ENTITIES_RECEIVABLES if new_format else ENTITIES
    rows_out, report, failures, skipped, notes = [], [], [], [], []

    for entity, cfg in entities.items():
        names = [s for s in cfg['sheets'] if s in wb.sheetnames]
        if not names:
            skipped.append((entity, 'no sheet in this pack'))
            continue
        if not cfg.get('all_sheets'):
            names = names[:1]
        ent_rows, sheet_total = [], 0.0
        for s in names:
            rows = read_sheet(wb[s])
            if cfg['layout'] == 'template':
                got, tot = parse_template(rows)
            elif cfg['layout'] == 'zaac':
                got, tot = parse_zaac(rows, notes)
            elif cfg['layout'] == 'mena':
                res, why = parse_mena(rows, a.period)
                if res is None:
                    skipped.append((entity, why))
                    break
                got, tot = res
            else:
                got, tot = parse_generic(rows, cfg)
            ent_rows += got
            sheet_total = None if tot is None or sheet_total is None else sheet_total + tot
        else:
            for r in ent_rows:
                r.update(period=a.period, company_name=entity,
                         reporting_date=reporting_date)
                r['currency'] = r['currency'] or cfg['ccy']
            ours = sum(r['total'] or 0.0 for r in ent_rows)
            diff = None if sheet_total is None else ours - sheet_total
            report.append((entity, len(ent_rows), cfg['ccy'], ours, sheet_total, diff,
                           summary.get(entity)))
            # A sheet total may be struck on the buckets while a client's own
            # Total cell is typed differently: tie on either, and list the rows.
            ours_b = sum(sum(r[c] for c, _, _ in SEED_BUCKETS) for r in ent_rows)
            odd = [r for r in ent_rows
                   if abs(sum(r[c] for c, _, _ in SEED_BUCKETS) - (r['total'] or 0)) > 0.01]
            if diff is not None and abs(diff) > 1 and abs(ours_b - sheet_total) <= 1:
                notes.append(f'{entity}: ties on the buckets; these clients\' own Total '
                             'differs from their buckets (stated Total kept): '
                             + '; '.join(f'{r["client_name"]} {r["total"]:,.2f} vs '
                                         f'{sum(r[c] for c, _, _ in SEED_BUCKETS):,.2f}'
                                         for r in odd))
            elif diff is not None and abs(diff) > 1 \
                    and abs(diff) <= 1e-4 * abs(sheet_total):
                # whole-unit packs (DRC, Nigeria, Rwanda) round each column of
                # the total row; a few units on a six-figure total is that
                notes.append(f'{entity}: client rows differ from the sheet total by '
                             f'{diff:,.2f} {cfg["ccy"]} (rounding in the pack)')
            elif diff is not None and abs(diff) > 1 and entity != 'MALAWI':
                failures.append(entity)
            elif diff is not None and abs(diff) > 1:
                notes.append(f'{entity}: the sheet\'s total row disagrees with its client '
                             'rows; client rows kept (see docstring)')
            rows_out += ent_rows
    wb.close()

    print(f'{a.period} from {os.path.basename(a.pack)}\n')
    print(f'{"entity":8s} {"rows":>5s} {"ccy":4s} {"client rows":>18s} '
          f'{"sheet total":>18s} {"difference":>16s} {("summary (local)" if new_format else "summary (KES)"):>16s}')
    def fmt(v, width, dp):
        return f'{v:>{width},.{dp}f}' if v is not None else '-'.rjust(width)
    for e, n, ccy, ours, st, diff, summ in report:
        print(f'{e:8s} {n:5d} {ccy:4s} {fmt(ours, 18, 2)} {fmt(st, 18, 2)} '
              f'{fmt(diff, 16, 2)} {fmt(summ, 16, 0)}')
    for n in notes:
        print("note: " + n)
    for e, why in skipped:
        print(f'{e:8s} not loaded: {why}')
    mism = sum(1 for r in rows_out
               if abs(sum(r[c] for c, _, _ in SEED_BUCKETS) - (r['total'] or 0)) > 0.01)
    print(f'\n{len(rows_out)} client rows; {mism} whose buckets do not sum to their total '
          f'(unaged amounts, or the client\'s own total)')

    if failures:
        sys.exit(f'\nclient rows do not tie to the sheet total for: {", ".join(failures)}'
                 ' -- not written')
    if not a.write:
        print('\ndry run -- pass --write to update the seed')
        return

    with open(a.seed, newline='', encoding='utf-8') as f:
        kept = [r for r in csv.DictReader(f) if r['period'] != a.period]
    with open(a.seed, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(kept)
        for r in rows_out:
            w.writerow({k: (round(v, 4) if isinstance(v, float) else v)
                        for k, v in r.items()})
    print(f'\nwrote {a.seed}: {len(kept)} rows kept, {len(rows_out)} rows for {a.period}')


if __name__ == '__main__':
    main()
