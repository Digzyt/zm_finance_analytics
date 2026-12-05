#!/usr/bin/env python3
"""Load the group Earnings Listing into the earnings_listing seed.

    python Scripts/extract_earnings_listing.py --period 2026-10 --listing "<listing>.xlsx"
    python Scripts/extract_earnings_listing.py --period 2026-10 --listing "<listing>.xlsx" --write
    dbt seed --select earnings_listing --full-refresh && dbt build --selector after_earnings

Reading the sheets
------------------
Every section is found by its own label ("ACTUARIAL FEES", "ADMIN CLIENTS",
"Scheme Name", "Business Type", ...) and every month by its header cell, never by
a fixed row or column number: the listing grows each month, and from October
2026 ZAAC's ZFRF block has a blank column between July and August. A label that
cannot be found stops the run with the label's name, rather than reading the
wrong rows. (Until September 2026 this script used fixed row numbers.)

Source
------
`Earnings Listing as at <Month> <Year>.xlsx`, one sheet per entity in that
entity's own layout, year to date. It is a separate dataset from the trial
balance: revenue by client, department and sector. The whole seed is replaced
on each load, because each listing restates the year to date.

Output
------
One row per listing line and month, in the entity's functional currency and
with income positive. `period_basis` is 'month' where the sheet says which month
a line belongs to, and 'ytd' where it only states a year-to-date figure (ZARIB
other income and annuities, ZAMRE and ZATL interest, MENA interest, Malawi sundry
income, all of Uganda, and any ZHL amount the ledger total carries but its lines
do not itemise). 'ytd' rows sit
in the listing's own period, so they add up correctly to year to date but
do not form a monthly trend.

Choices the sheets force
------------------------
* DRC lists its commissions twice: one combined block, then the same rows again
  by department. Only the combined block is read.
* Malawi's Mwafuli fees are stated as "95% private and 5% public", so each line
  becomes two rows. The percentage in the sheet's text is a dragged formula
  (96%, 97% ...); the group's own Revenue sheet applies 95/5 throughout.
* Dates are a mix of real dates, US text and day/month-swapped dates. Rwanda's
  commissions apply the swap rule in rwanda_month; the ZAAC actuarial and SaaS
  sections take the month from the sheet's own month blocks and labels. Each is
  checked against the sheet's monthly summary.
* Departments are the entity's own: the Department column where there is one
  (ZARIB, ZAMRE, DRC, Rwanda), the section for ZAAC, otherwise the revenue line.

Checks
------
Each entity and revenue line must equal the listing's `Revenue - Foreign
currency` sheet, and months must equal the monthly summaries of ZAAC, Rwanda and
C&P, within rounding (Rwanda's commissions are RWF 8 off 480m on whole-franc
rows). --write refuses if any of these fail. The sector split is compared too, but
only reported, because the Revenue sheet's split disagrees with some entity
sheets (see the printed notes). The hidden `Summary` sheet has #REF! errors and
is not read.
"""
import hashlib
from collections import Counter
import argparse
import calendar
import csv
import datetime as dt
import os
import re
import sys
from collections import defaultdict

import openpyxl

SEED = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'seeds', 'reference',
                    'earnings_listing.csv')
COLUMNS = ['period', 'period_basis', 'company_name', 'revenue_line', 'department', 'division',
           'sector', 'client_name', 'customer_type', 'business_type', 'insurer_name',
           'class_of_business', 'description', 'document_ref', 'currency', 'premium_local',
           'amount_local', 'source_sheet', 'source_row']
LINES = {'actuarial_fees': 'Actuarial Fees', 'pension_admin_fee': 'Pension Admin Fee',
         'umbrella_fund': 'Umbrella Fund', 'insurance_commissions': 'Insurance Commissions',
         'saas_income': 'SAAS (Software as a Service)', 'retail_income': 'Retail',
         'other_income': 'Other Income'}
# Revenue - Foreign currency: the row of each line's Total, and each entity's column.
CONTROL_ROWS = {'actuarial_fees': 11, 'pension_admin_fee': 15, 'umbrella_fund': 19,
                'insurance_commissions': 23, 'saas_income': 27, 'retail_income': 31,
                'other_income': 35}
CONTROL_COLS = {'ZARIB': 2, 'ZAAC': 3, 'C&P': 4, 'ZAMRE': 5, 'ZHL': 6, 'MENA': 7, 'NIGERIA': 8,
                'ZATL': 9, 'RWANDA': 10, 'DRC': 11, 'MALAWI': 12, 'UGANDA': 13}
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})


def num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.replace(',', '').strip()
        if re.fullmatch(r'-?\d+(\.\d+)?', s):
            return float(s)
    return None


def text(v):
    if v is None:
        return ''
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v).is_integer() else str(v)
    return re.sub(r'\s+', ' ', str(v)).strip()


def sector_of(v, default='Private'):
    s = text(v).upper()
    if s.startswith('PUBLIC'):
        return 'Public'
    if s.startswith('PRIVATE') or s == 'PPP':
        return 'Private'
    return default


def month_of(v):
    """Month number from a date cell: a real date, dd/mm/yy text, or a month name."""
    if isinstance(v, (dt.datetime, dt.date)):
        return v.month
    s = text(v)
    if s.lower() in MONTHS:
        return MONTHS[s.lower()]
    m = re.fullmatch(r'(\d{1,2})/(\d{1,2})/(\d{2,4})', s)
    if m:
        return int(m.group(2))
    m = re.fullmatch(r'(\d{4})-(\d{2})(-\d{2})?( .*)?', s)
    if m:
        return int(m.group(2))
    return None


def rwanda_month(v):
    """Rwanda types US dates: text stays m/d/yyyy; a date Excel could read has
    day and month swapped unless its day is above 12; dd/mm/yyyy text and serial
    numbers also occur."""
    if isinstance(v, (dt.datetime, dt.date)):
        return v.day if v.day <= 12 else v.month
    n = num(v)
    if n is not None:
        return (dt.datetime(1899, 12, 30) + dt.timedelta(days=n)).month
    m = re.fullmatch(r'(\d{1,2})/(\d{1,2})/(\d{2,4})', text(v))
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        return b if a > 12 else a
    return None


def c(r, i):
    return r[i - 1] if i - 1 < len(r) else None


class Listing:
    def __init__(self, path, period):
        self.wb = openpyxl.load_workbook(path, data_only=True)
        self.year = int(period[:4])
        self.last = int(period[5:])
        self.period = period
        self.rows = []
        self.ties = []     # (company, line, sheet, row, {month: column}) to tie by month
        self.notes = []    # printed with the checks; not blocking
        self._sheets = {}

    def sheet(self, name):
        """A sheet by name, ignoring case and stray spaces ('Zarib' became 'ZARIB')."""
        key = name.strip().lower()
        if key not in self._sheets:
            match = [n for n in self.wb.sheetnames if n.strip().lower() == key]
            if not match:
                raise KeyError(f'no sheet {name!r} in the listing')
            ws = self.wb[match[0]]
            self._sheets[key] = (ws.title, {i: r for i, r in
                                            enumerate(ws.iter_rows(values_only=True), 1)})
        return self._sheets[key][1]

    def title(self, name):
        self.sheet(name)
        return self._sheets[name.strip().lower()][0]

    def add(self, sheet, row, company, line, amount, month=None, currency='KES', department=None,
            **kw):
        amount = amount or 0.0
        premium = kw.pop('premium', None)
        if abs(amount) < 0.005 and not premium:
            return
        rec = dict.fromkeys(COLUMNS, '')
        rec.update(kw)
        rec.update(period=f'{self.year}-{month:02d}' if month else self.period,
                   period_basis='month' if month else 'ytd', company_name=company,
                   revenue_line=line, department=department or LINES[line], currency=currency,
                   premium_local=premium if premium is not None else '',
                   amount_local=round(amount, 4), source_sheet=self.title(sheet), source_row=row)
        self.rows.append(rec)

    def monthly(self, sheet, row, r, cols, company, line, **kw):
        """One row per month, the month's column taken from the block's header row."""
        for m in range(1, self.last + 1):
            if m in cols:
                self.add(sheet, row, company, line, num(c(r, cols[m])), month=m, **kw)

    def month_cols(self, r):
        """Header row -> {month: column}: real dates of the listing's year, or month
        names. A blank spacer column between months (ZAAC ZFRF) is simply skipped."""
        out = {}
        for j in range(1, len(r) + 1):
            v = c(r, j)
            if isinstance(v, (dt.datetime, dt.date)):
                if v.year == self.year:
                    out.setdefault(v.month, j)
                continue
            t = text(v).lower().rstrip('.')
            if t in MONTHS:
                out.setdefault(MONTHS[t], j)
        missing = [m for m in range(1, self.last + 1) if m not in out]
        if missing:
            raise ValueError(f'month header {[text(x) for x in r]} lacks months {missing}')
        return out


def find(s, pattern, col=None, start=1, end=None, need=None):
    """First row from `start` whose cell (in `col`, or any cell) matches `pattern`;
    with `need`, that row must also carry a number in column `need`. The sheets are
    located by their own labels, so a listing that grows by a few rows still reads."""
    rx = re.compile(pattern, re.I)
    for i in range(start, (end or max(s)) + 1):
        r = s.get(i, ())
        cols = [col] if col else range(1, len(r) + 1)
        if any(rx.search(text(c(r, j))) for j in cols) and (need is None or num(c(r, need)) is not None):
            return i
    raise ValueError(f'no row matching {pattern!r} from row {start}')


def load_c_and_p(x):
    s = x.sheet('C&P')
    hdr = find(s, r'^CORPORATE TRUSTE', col=2)
    cols = x.month_cols(s[hdr])
    tot = find(s, r'^Total C&P', col=2, start=hdr)
    for i in range(hdr + 1, tot):
        if text(c(s[i], 2)):
            x.monthly('C&P', i, s[i], cols, 'C&P', 'pension_admin_fee',
                      client_name=text(c(s[i], 2)), sector=sector_of(c(s[i], 3)))
    x.ties.append(('C&P', 'pension_admin_fee', 'C&P', tot, cols))
    # "Other Income" is a heading and then a row of the same name; the row carries months.
    oi = find(s, r'^Other Income$', col=2, start=tot, need=cols[1] if 1 in cols else None)
    if not any(num(c(s[oi], j)) is not None for j in cols.values()):
        oi = find(s, r'^Other Income$', col=2, start=oi + 1)
    x.monthly('C&P', oi, s[oi], cols, 'C&P', 'other_income', client_name='Other Income',
              sector='Private')


def load_zaac(x):
    s = x.sheet('ZAAC')
    co = 'ZAAC'
    summ = find(s, r'^Summary$', col=1)
    scols = x.month_cols(s[summ])
    send = find(s, r'^TOTAL\s+EARNINGS', col=1, start=summ)

    def summary_row(pattern):
        return find(s, pattern, col=1, start=summ, end=send)

    # Actuarial: invoices in month blocks, each closed by the month's total in column 8.
    hdr = find(s, r'^DATE$', col=1, start=send)
    end = find(s, r'^TOTAL REVENUE', col=3, start=hdr)
    month = 1
    for i in range(hdr + 1, end):
        r = s[i]
        if num(c(r, 7)) is not None and text(c(r, 3)):
            x.add('ZAAC', i, co, 'actuarial_fees', num(c(r, 7)), month=month, department='Actuarial',
                  client_name=text(c(r, 3)), sector=sector_of(c(r, 4)),
                  business_type=text(c(r, 5)), document_ref=text(c(r, 6)))
        if num(c(r, 8)) is not None:
            month += 1
    x.ties.append((co, 'actuarial_fees', 'ZAAC', summary_row(r'^ACTUARIAL'), scols))

    # Consulting & Advisory: admin clients, then the one-off income above its total.
    hdr = find(s, r'^ADMIN CLIENTS', col=2, start=end)
    cols = x.month_cols(s[hdr])
    tot = find(s, r'^TOTALS? ADMIN', col=2, start=hdr)
    oth = find(s, r'^Other Income & o', col=2, start=tot)
    oend = find(s, r'^Total Other Inc', col=2, start=oth)
    for i in list(range(hdr + 1, tot)) + list(range(oth + 1, oend)):
        r = s[i]
        if text(c(r, 2)):
            x.monthly('ZAAC', i, r, cols, co, 'pension_admin_fee', department='Consulting & Advisory',
                      division='Other income & one-off' if i > oth else 'Admin clients',
                      client_name=text(c(r, 2)), sector=sector_of(c(r, 3)))
    x.ties.append((co, 'pension_admin_fee', 'ZAAC', summary_row(r'^CONSULTING'), scols))

    # ZFRF: schemes in several blocks, each under its own "Scheme Name" header;
    # subtotal rows have no scheme name.
    zf = find(s, r'^ZFRF$', col=1, start=oend)
    zend = find(s, r'^Total Revenue', start=zf)
    cols = None
    for i in range(zf + 1, zend):
        r = s.get(i, ())
        name = text(c(r, 3))
        if name == 'Scheme Name':
            cols = x.month_cols(r)
        elif name and cols:
            x.monthly('ZAAC', i, r, cols, co, 'umbrella_fund', department='ZFRF',
                      division=text(c(r, 1)), client_name=name, sector=sector_of(c(r, 4)),
                      document_ref=text(c(r, 2)))
    x.ties.append((co, 'umbrella_fund', 'ZAAC', summary_row(r'^ZFRF'), scols))

    # Retail: products under Vuna / Maisha / IDD headings.
    rh = find(s, r'^SECTOR', col=2, start=zend)          # the Retail block's month header
    cols = x.month_cols(s[rh])
    gt = find(s, r'^Grand Total', col=1, start=rh)
    division = ''
    for i in range(rh + 1, gt):
        r = s.get(i, ())
        name = text(c(r, 1))
        if not text(c(r, 2)) and name and name.lower() not in ('total', 'grand total'):
            division = name
        elif text(c(r, 2)) and name.lower() != 'total':
            x.monthly('ZAAC', i, r, cols, co, 'retail_income', department='Retail',
                      division=division, client_name=name, sector=sector_of(c(r, 2)))
    x.ties.append((co, 'retail_income', 'ZAAC', summary_row(r'^RETAIL'), scols))

    # SaaS: credits; the month comes from each block's "<Month> Report" label.
    sh = find(s, r'^Posting Date', col=1, start=gt)
    se = find(s, r'^Total Revenue', start=sh)
    block = []
    for i in range(sh + 1, se):
        r = s.get(i, ())
        if num(c(r, 8)) is not None and text(c(r, 3)):
            block.append((i, r))
        label = text(c(r, 10)).split(' ')[0].lower()
        if label in MONTHS:
            for j, b in block:
                x.add('ZAAC', j, co, 'saas_income', -num(c(b, 8)), month=MONTHS[label],
                      department='SaaS', client_name=text(c(b, 3)), sector=sector_of(c(b, 4)),
                      business_type=text(c(b, 5)), document_ref=text(c(b, 6)))
            block = []
    if block:
        raise ValueError(f'ZAAC SaaS rows {[j for j, _ in block]} have no month label')
    x.ties.append((co, 'saas_income', 'ZAAC', summary_row(r'^SAAS'), scols))

    # Other income: from October 2026 the listing states it only on the summary
    # (interest, management fees, dividends), month by month.
    for pattern, label in ((r'^OTHER INCOME\s*-\s*INT', 'Interest income'),
                           (r'^OTHER INCOME\s*-\s*M', 'Management fees'),
                           (r'^Dividend', 'Dividend income')):
        try:
            i = summary_row(pattern)
        except ValueError:
            continue
        x.monthly('ZAAC', i, s[i], scols, co, 'other_income', division=label,
                  client_name=label, sector='Private')


def load_zarib(x):
    s = x.sheet('ZARIB')
    co = 'ZARIB'
    for pattern, line, kw in ((r'^Interest Income', 'other_income', dict(client_name='Interest Income')),
                              (r'^Other Income', 'other_income', dict(client_name='Other Income')),
                              (r'^Annuities', 'retail_income', dict(department='Retail',
                                                                   client_name='Annuities'))):
        i = find(s, pattern, col=1, need=3)
        x.add('ZARIB', i, co, line, num(c(s[i], 3)), sector='Private', **kw)
    hdr = find(s, r'^Business Type', col=1)
    for i in range(hdr + 1, max(s) + 1):
        r = s[i]
        if not text(c(r, 1)):
            continue
        month = month_of(c(r, 2))
        if not month:
            raise ValueError(f'ZARIB row {i}: no month in {c(r, 2)!r}')
        x.add('ZARIB', i, co, 'insurance_commissions', num(c(r, 11)), month=month,
              department=text(c(r, 9)), client_name=text(c(r, 4)), sector=sector_of(c(r, 5)),
              customer_type=text(c(r, 6)), business_type=text(c(r, 1)), insurer_name=text(c(r, 7)),
              class_of_business=text(c(r, 8)), premium=num(c(r, 10)))


def load_zamre(x):
    s = x.sheet('ZAM Re')
    co = 'ZAMRE'
    i = find(s, r'^Interest Income', col=1, need=3)
    x.add('ZAM Re', i, co, 'other_income', num(c(s[i], 3)), client_name='Interest Income',
          sector='Private')
    hdr = find(s, r'^Insured$', col=1)
    for i in range(hdr + 1, max(s) + 1):
        r = s[i]
        if not text(c(r, 1)):
            break
        x.add('ZAM Re', i, co, 'insurance_commissions', num(c(r, 8)), month=month_of(c(r, 9)),
              department=text(c(r, 6)), client_name=text(c(r, 1)), sector=sector_of(c(r, 2)),
              insurer_name=text(c(r, 4)), class_of_business=text(c(r, 5)), premium=num(c(r, 7)))


def load_zhl(x):
    """Two ledger blocks (interest, then other income such as dividends), each closed
    by a total row. Income is credit less debit; a debit may sit in any of the
    merged Debit columns (9-11)."""
    s = x.sheet('ZHL')
    first = find(s, r'^Other Income$', col=1)
    blocks = [(first, find(s, r'^Interest Income$', col=1, start=first))]
    try:
        o = find(s, r'^I\d+ Other Inc', col=1, start=blocks[0][1])
        blocks.append((o, find(s, r'^Other Income$', col=1, start=o)))
    except ValueError:
        pass
    for a, b in blocks:
        itemised = 0.0
        for i in range(a + 1, b):
            r = s.get(i, ())
            month = month_of(c(r, 1))
            if not month:
                continue
            debit = sum(num(c(r, j)) or 0 for j in (9, 10, 11))
            credit = sum(num(c(r, j)) or 0 for j in (12, 13))
            itemised += credit - debit
            x.add('ZHL', i, 'ZHL', 'other_income', credit - debit, month=month,
                  client_name=text(c(r, 4)), sector=sector_of(c(r, 3)),
                  business_type=text(c(r, 2)))
        # The block's total row states the ledger balance (column 14). In October
        # 2026 the interest lines fell 580,825.14 short of it, and the TB agrees
        # with the stated balance, so the gap is a line missing from the detail:
        # carried as one year-to-date row, labelled, rather than dropped.
        stated = num(c(s[b], 14))
        if stated is not None and abs(stated - itemised) > 1:
            x.add('ZHL', b, 'ZHL', 'other_income', stated - itemised, sector='Private',
                  client_name='Not itemised in the listing', division=text(c(s[b], 1)))
            x.notes.append(f'ZHL {text(c(s[b], 1))}: itemised lines {itemised:,.2f}, block total '
                           f'{stated:,.2f}; {stated - itemised:,.2f} added as "Not itemised '
                           'in the listing"')


def load_tanzania(x):
    s = x.sheet('Tanzania')
    hdr = find(s, r'^Invoice Date', col=3)
    for i in range(hdr + 1, max(s) + 1):
        r = s[i]
        if not text(c(r, 4)):
            break
        x.add('Tanzania', i, 'ZATL', 'actuarial_fees', num(c(r, 6)), month=month_of(c(r, 3)),
              currency='TZS', client_name=text(c(r, 4)), sector=sector_of(c(r, 5)))
    i = find(s, r'Interest Incom', col=4, need=6)
    x.add('Tanzania', i, 'ZATL', 'other_income', num(c(s[i], 6)), currency='TZS',
          client_name='Interest Income', sector='Private')


def load_nigeria(x):
    s = x.sheet('Nigeria')
    hdr = find(s, r'^Month$', col=1)
    end = find(s, r'^Total YTD', col=4, start=hdr)
    for i in range(hdr + 1, end):
        r = s[i]
        if month_of(c(r, 1)) and num(c(r, 5)) is not None:
            x.add('Nigeria', i, 'NIGERIA', 'actuarial_fees', num(c(r, 5)), month=month_of(c(r, 1)),
                  currency='NGN', client_name=text(c(r, 2)), sector=sector_of(c(r, 3)),
                  description=text(c(r, 4)))
    b = find(s, r'^Bad Debts Recove', col=1, start=end)
    bend = find(s, r'^Total YTD', col=4, start=b)
    for i in range(b + 1, bend):
        r = s[i]
        if month_of(c(r, 1)) and num(c(r, 5)) is not None:
            x.add('Nigeria', i, 'NIGERIA', 'other_income', num(c(r, 5)), month=month_of(c(r, 1)),
                  currency='NGN', client_name='Bad Debts Recovered', sector='Private')


def load_drc(x):
    s = x.sheet('DRC')
    hdr = find(s, r'^Business Type', col=1)
    for i in range(hdr + 1, max(s) + 1):
        r = s[i]
        if not text(c(r, 1)):
            break  # the rows after this are the same commissions again, by department
        x.add('DRC', i, 'DRC', 'insurance_commissions', num(c(r, 10)), month=month_of(c(r, 2)),
              currency=text(c(r, 8)) or 'USD', department=text(c(r, 7)), client_name=text(c(r, 3)),
              sector=sector_of(c(r, 11)), customer_type=text(c(r, 4)), business_type=text(c(r, 1)),
              insurer_name=text(c(r, 5)), class_of_business=text(c(r, 6)), premium=num(c(r, 9)))


def load_rwanda(x):
    s = x.sheet('Rwanda')
    co, ccy = 'RWANDA', 'RWF'
    summ = find(s, r'^Revenue-Line', col=1)
    scols = x.month_cols(s[summ])
    for pattern, line in ((r'^ACTUARIAL FEES', 'actuarial_fees'),
                          (r'^PENSION ADMIN FE', 'pension_admin_fee')):
        a = find(s, pattern, col=1, start=summ + 1)
        for i in range(a + 2, max(s) + 1):    # skip the account-number row under the heading
            r = s[i]
            if not text(c(r, 1)):
                break
            x.add('Rwanda', i, co, line, num(c(r, 4)), month=month_of(c(r, 1)), currency=ccy,
                  client_name=text(c(r, 6)), sector=sector_of(c(r, 7)), description=text(c(r, 3)))
    for pattern, line in ((r'^Actuarial', 'actuarial_fees'), (r'^Pension Admin', 'pension_admin_fee'),
                          (r'^Insurance Commis', 'insurance_commissions')):
        x.ties.append((co, line, 'Rwanda', find(s, pattern, col=1, start=summ), scols))
    ic = find(s, r'^INSURANCE COMMIS', col=1, start=summ + 10)
    hdr = find(s, r'^Date$', col=1, start=ic)
    i = hdr
    for i in range(hdr + 1, max(s) + 1):
        r = s[i]
        if not text(c(r, 3)):
            break
        month = rwanda_month(c(r, 1))
        if not month:
            raise ValueError(f'Rwanda row {i}: no month in {c(r, 1)!r}')
        x.add('Rwanda', i, co, 'insurance_commissions', num(c(r, 11)), month=month, currency=ccy,
              department=text(c(r, 8)).title(), client_name=text(c(r, 3)), sector=sector_of(c(r, 4)),
              division=text(c(r, 5)), insurer_name=text(c(r, 6)), class_of_business=text(c(r, 7)),
              document_ref=text(c(r, 2)), premium=num(c(r, 9)))
    cols = x.month_cols(s[find(s, r'^Jan$', start=i)])   # the small table under the listing
    for pattern in (r'^Interest income', r'^Sundry Income'):
        j = find(s, pattern, col=2, start=i)
        x.monthly('Rwanda', j, s[j], cols, co, 'other_income', currency=ccy,
                  client_name=text(c(s[j], 2)), sector='Private')


def load_malawi(x):
    s = x.sheet('Malawi')
    co, ccy = 'MALAWI', 'MWK'
    inv = find(s, r'^INVESTMENT INCOM', col=1)
    pen = find(s, r'^Pension Admin Fe', col=1, start=inv)
    for i in range(inv + 1, pen):
        r = s[i]
        if num(c(r, 4)) is not None and month_of(c(r, 2)):
            x.add('Malawi', i, co, 'other_income', num(c(r, 4)), month=month_of(c(r, 2)),
                  currency=ccy, division='Investment income', client_name=text(c(r, 3)),
                  sector=sector_of(c(r, 6)))
    client = ''
    end = find(s, r'^TOTAL LEDGER', col=3, start=pen)
    for i in range(pen + 1, end):
        r = s[i]
        amount = num(c(r, 4))
        name = text(c(r, 3))
        if amount is None:
            if name and ':' not in name:
                client = name
            continue
        if not month_of(c(r, 2)):
            continue
        kw = dict(month=month_of(c(r, 2)), currency=ccy, client_name=client, description=name)
        # Mwafuli fees: "95% private and 5% public"; the sheet's percentage is a
        # dragged formula (96%, 97% ...), the group applies 95/5 throughout.
        if client.upper().startswith('MWAFULI') or \
                '5%PUBLIC' in text(c(r, 5)).upper().replace(' ', ''):
            x.add('Malawi', i, co, 'pension_admin_fee', amount * 0.95, sector='Private', **kw)
            x.add('Malawi', i, co, 'pension_admin_fee', amount * 0.05, sector='Public', **kw)
        else:
            x.add('Malawi', i, co, 'pension_admin_fee', amount, sector=sector_of(c(r, 5)), **kw)
    i = find(s, r'^Sundry Income', col=3, start=end, need=4)
    x.add('Malawi', i, co, 'other_income', num(c(s[i], 4)), currency=ccy,
          client_name='Sundry Income', sector='Private')


def load_uganda(x):
    s = x.sheet('Uganda')
    hdr = find(s, r'^Pension Admin Fe', col=2)
    end = find(s, r'^TOTAL$', col=1, start=hdr)
    for i in range(hdr + 1, end):
        if text(c(s[i], 2)):
            x.add('Uganda', i, 'UGANDA', 'pension_admin_fee', num(c(s[i], 3)), currency='UGX',
                  client_name=text(c(s[i], 2)), sector=sector_of(c(s[i], 4)))
    i = find(s, r'^Other Income$', col=2, start=end, need=3)
    x.add('Uganda', i, 'UGANDA', 'other_income', num(c(s[i], 3)), currency='UGX',
          client_name='Other Income', sector='Private')


def load_mena(x):
    s = x.sheet('Mena')
    hdr = find(s, r'^Date$', col=1)
    end = find(s, r'^Total$', col=2, start=hdr)
    for i in range(hdr + 1, end):
        r = s[i]
        if num(c(r, 5)) is not None and month_of(c(r, 1)):
            x.add('Mena', i, 'MENA', 'actuarial_fees', -num(c(r, 5)), month=month_of(c(r, 1)),
                  currency='AED', client_name=text(c(r, 2)), sector=sector_of(c(r, 3)),
                  business_type=text(c(r, 4)))
    i = find(s, r'Interes', col=2, start=end, need=5)
    x.add('Mena', i, 'MENA', 'other_income', -num(c(s[i], 5)), currency='AED',
          client_name='Interest Income', sector='Private')


def tolerance(want):
    return max(1.0, abs(want) * 1e-7)


def check(x):
    """Returns the failures that block --write; prints the sector notes."""
    fails = []
    ctl = x.sheet('Revenue - Foreign currency')
    got = defaultdict(float)
    for r in x.rows:
        got[(r['company_name'], r['revenue_line'])] += r['amount_local']
        got[(r['company_name'], r['revenue_line'], r['sector'])] += r['amount_local']
    print('Entity total against Revenue - Foreign currency:')
    notes = []
    for co, col in CONTROL_COLS.items():
        total = 0.0
        for line, row in CONTROL_ROWS.items():
            want = num(c(ctl[row], col)) or 0.0
            have = got[(co, line)]
            total += have
            if abs(have - want) > tolerance(want):
                fails.append(f'{co} {line}: rows {have:,.2f}, Revenue sheet {want:,.2f}')
            for sector, off in (('Public', -2), ('Private', -1)):
                w = num(c(ctl[row + off], col)) or 0.0
                h = got[(co, line, sector)]
                if abs(h - w) > 1:
                    notes.append(f'  {co} {line} {sector}: rows {h:,.2f}, Revenue sheet {w:,.2f}')
        print(f'  {co:8} {total:>20,.2f}  control {num(c(ctl[37], col)) or 0:>20,.2f}')

    for company, line, sheet, row, cols in x.ties:
        src = x.sheet(sheet)[row]
        for m in range(1, x.last + 1):
            have = sum(r['amount_local'] for r in x.rows
                       if r['company_name'] == company and r['revenue_line'] == line
                       and r['period_basis'] == 'month' and r['period'] == f'{x.year}-{m:02d}')
            want = num(c(src, cols[m])) or 0.0
            # Rwanda states whole francs and rounds its summary: a few francs a month
            tol = max(tolerance(want), 10.0 if company == 'RWANDA' else 0.0)
            if abs(have - want) > tol:
                fails.append(f'{company} {line} month {m}: rows {have:,.2f}, summary {want:,.2f}')
    for n in x.notes:
        print('note: ' + n)
    if notes:
        print('Sector split differs from the Revenue sheet (reported, not blocking):')
        print('\n'.join(notes))
    return fails


# --- Named individuals ------------------------------------------------------------
# Private people's names never reach the seed, which is committed to the repo. Their
# rows keep every amount, department and sector; only the name and document number go.
# source_sheet and source_row still lead back to the raw file, kept outside the repo.
#   * customer_type Individual: masked (ZARIB, DRC).
#   * Rwanda has no customer type and many private clients, so it masks by default and
#     keeps a name only if it is plainly an organisation. A new company stays masked
#     until it is added below, which fails safe.
#   * People elsewhere, labelled Corporate or unlabelled, are listed by hash so the
#     names stay out of the repo. To add one, hash the name in upper case with single
#     spaces: hashlib.sha256(name.encode()).hexdigest()
MASKED_CLIENT = 'Individual client'
RWANDA_ORG_WORD = re.compile(
    r'\b(LTD|LIMITED|PLC|INC|COMPANY|INSURANCE|SACCO|HOSPITAL|SCHOOL|COLLEGE|ARCHIDIOCESE|'
    r'DIOCESE|PAROISSE|FOUNDATION|ASSOCIATION|INTERNATIONAL|CONGREGATION|COMMISSION|SEMINAIRE|'
    r'ECOLE|COOPERATIVE|INSTITUTION|INITIATIVE|INCOME)\b', re.I)
RWANDA_ORGS = {
    'AC MOBILITY',
    'ACCESS TO FINANCE RWANDA',
    'AGENCE FRANNCAISE DE DEVELOPEMENT(AFD)',
    'AOS',
    'ARCHIDI0CESE CATHOLIQUE DE KIGALI/ RUSHUBI CHURCH',
    'ARCHIDIOCESE DE KIGALI/KIGARAMA',
    'ARCHIDIOCESE DE KIGALI/PAROISE CATHOLIQUE SAINT MICHEL',
    'ARCHIDIOCESE DE KIGALI/PAROISSE CATHOLIQUE SAINT MICHEL',
    'ARCHIDIOCESE DE KIGALI/PAROISSE KARENGE',
    'BANK DE KIGALI(BK)',
    'BEN SPECIALIZED ENGINEERING',
    'BUFMAR',
    'CARITAS DIOCESE DE KIGALI/PAROISSE RUHUHA',
    'CENTRE DE CHIRURGIE ORTHOPEDIQUE',
    'ENVIROSERVE RWANDA GREEN PARK LTD/E-WASTE DISMANTLING FACILITY',
    'GACURIRO TSS',
    'GIFT HOTEL',
    'INVENTION BUSINESS CONSTRUCTION',
    'JAVA RWANDA',
    'JV HOLLAND GREEN TECH-VDS ACAMPO&ECOMEM CO LTD',
    'JV SOLIDA/SALVI',
    'MAKUZA BUSINESS GROUP LTD /MARKET SHOPPING CENTER',
    'OLDMUTUAL',
    'PAROISSE KABUGA/ ARCHIDIOCESE DE KIGALI',
    'PINK MANGO/ASANTII RWANDA LTD',
    'REAL CONTRACTORS',
    'ROBERT FRESH CHICKEN &FOOD SUPPLY LTD/HEINGJUN RWANDA LTD',
    'ROS',
    'RWANDA BRIDGES TO JUSTICE RBJ',
    'SAINT JOSEPH INTEGRATED TECHNICALCOLLEGE',
    'SALVI RWANDA',
    'SCON',
    'SCONS',
    'SMART AFRICA',
    'SOGECCO LTD/SOCIETE GENERALE DE ETUDE DE COMMERCE ET DE CONSTRUCTION',
    'SOGECO LTD/SOCIETE GENERALE DE ETUDE DE COMMERCE ET DE CONSTRUCTION',
    'TRANSAFRICA',
    'URUNANA DEVELOPMENT COMMUNICATION',
    'VINE PHARMACY',
    'VOLCANO STEPBACK GROUP',
    'ZAMARA ACTUARIES ADMINISTRATORS & INSURANCE BROKERS',
}
PEOPLE_SHA256 = {
    '2f24c27a3d33f8a231098d440bc51e67f811d862054928bc599ae635e568db4e',
    '5d88072c2898bad77d1cfb294484ea1660d88c12a5b95f867d7127721fb537c6',
    '6aa619b4cb959defc0d3536838a7f10b11f7b7e7975b00e42c4557eb753ab4d2',
    '6b123034c46aa581fa3a7db3ed1bad7a36a349eb61d5c7bb847e26e1abd07088',
    '81e9f01d053c2fef094118bc3d4aa67ae1972e6e4c38116e5de428062b586aed',
    '86791e52f8344c085b977c3fd1ec78d2dc1c15cc86f59b3c5126ecfbfb729b87',
    'a9b8dc60df203fb41d0433ab38a673aa80c0fc8544bbe3316998c2bae01c7c26',
    'acaf85ae3eb48927cf27ca85cb0d118db96bb00282fa8883d1c863ae18b2f87c',
    'be88bf535f319f05b51e8a32902f6ae2d200a1612593340691b403a1066e1fdc',
    'c9359514fc6665072e2709b59566f016fcac2c1d861f8a9e66191952de5fbdd3',
    'de695bd2cb4ffb3790bba73750d8366f0199b8f40e6cb475199f567630618094',
    'e38b03f61b52502128ca44424704f12a11670af21c93ae60b5e5a546dcd6fdab',
    'e8b05dad849ca6d5e4ff68370ad4fc7d4a64313ed1397783e291f9c7b3ff72f6',
    'f1080a055e33ef6d887d439917d05f175c9f76880d0d5fdcadbf60551e7ca350',
    'f6574d9aa305cc7d0516131306d262226b33a1a4c7bbc701d856fdf2b5738cf5',
}


def is_person(rec):
    name = ' '.join(rec['client_name'].upper().split())
    if rec['customer_type'].lower() == 'individual':
        return True
    if hashlib.sha256(name.encode()).hexdigest() in PEOPLE_SHA256:
        return True
    if rec['company_name'] != 'RWANDA' or name in RWANDA_ORGS:
        return False
    # A slash or hyphen usually pairs a company with a named person.
    return '/' in name or '-' in name or not RWANDA_ORG_WORD.search(name)


def mask_individuals(rows):
    masked = Counter()
    for rec in rows:
        if is_person(rec):
            rec['client_name'] = MASKED_CLIENT
            rec['document_ref'] = ''
            masked[rec['company_name']] += 1
    print('Individuals masked: ' + (', '.join(f'{k} {v:,}' for k, v in sorted(masked.items())) or 'none'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--period', required=True, help='as-at month, YYYY-MM')
    ap.add_argument('--listing', required=True)
    ap.add_argument('--write', action='store_true')
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    x = Listing(a.listing, a.period)
    for load in (load_c_and_p, load_zaac, load_zarib, load_zamre, load_zhl, load_tanzania,
                 load_nigeria, load_drc, load_rwanda, load_malawi, load_uganda, load_mena):
        load(x)
    print(f'{len(x.rows):,} rows')
    fails = check(x)
    mask_individuals(x.rows)
    if fails:
        print('FAILED:')
        print('\n'.join('  ' + f for f in fails))
    if not a.write:
        print('Dry run. Nothing written.')
        return
    if fails:
        sys.exit('Not written: fix the failures above first.')
    with open(SEED, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, COLUMNS, lineterminator='\r\n')
        w.writeheader()
        w.writerows(x.rows)
    print(f'Wrote {SEED}')


if __name__ == '__main__':
    main()
