#!/usr/bin/env python3
"""extract_eliminations.py - build seeds/reference/elimination_journal.csv from the
client's own consolidation columns on 'KES consolidated TB'.

Every monthly Consolidated Accounts pack carries the client's elimination and
adjustment journals as columns to the right of the entity 'total' column (Excel
columns P to AH). Each column is one journal; each non-zero cell is a posting
against a consolidated account row, and the row's 'Categories' label (column A)
names the statement line. The figures are as-at balances, not movements, and
fct_consolidated_tb joins eliminations on the exact period - so every month needs
its own full set.

    python Scripts/extract_eliminations.py                 # dry run, Apr-Sep, prints the check
    python Scripts/extract_eliminations.py --write         # rewrite the seed for those periods
    python Scripts/extract_eliminations.py --periods 2026-10 --write

Journal IDs keep the convention of the original April seed: ELIM-<period>-<Excel
column number>, so ELIM-2026-09-17 is column Q (investment in Malawi) for
September and the same journal can be followed month to month.

Rules, each of which is checked rather than assumed:

* Column headings must match COLUMNS exactly (normalised). A renamed, inserted or
  moved column stops the run - silent positional reading is how heading drift
  travelled unnoticed elsewhere in this project.
* Rows with no Categories label are the client's own column-check row (it holds the
  net of the column). They are reported, never posted.
* Every Categories label must be in CATEGORY. 'Income Statement-*' rows are keyed
  by account instead, through PL_ACCOUNT, because that category spans many lines.
* Postings are aggregated to (journal, statement line). Journals are NOT plugged:
  where the client's own column does not net to nil the imbalance is carried
  through and surfaces in tests/assert_elimination_journals_balance.sql.

Periods not being extracted are kept from the existing seed untouched. An audit of
every source cell is written to Scripts/out/elimination_extract_audit.csv.

This reads Finance's journals off the pack as an interim, exactly as fx_rate does,
until Finance submits them on T04 (Templates/T04_Elimination_Journals_Submission).
"""
import argparse
import collections
import csv
import os
import re
import sys

import openpyxl
from openpyxl.utils import get_column_letter

HERE = os.path.dirname(os.path.abspath(__file__))
DM = os.path.dirname(HERE)
ROOT = os.path.dirname(DM)
SEED = os.path.join(DM, 'seeds', 'reference', 'elimination_journal.csv')
SL = os.path.join(DM, 'seeds', 'reference', 'statement_line.csv')
OUT = os.path.join(HERE, 'out')
PACKS = os.path.join(ROOT, 'Finance Templates', '2026 TBs', 'Consolidated Accounts')
sys.path.insert(0, HERE)
import reseed_from_packs as R   # noqa: E402  MONTH_FILES

TAB = 'KES consolidated TB'
FIRST_DATA_ROW = 7
DEFAULT_PERIODS = ['2026-04', '2026-05', '2026-06', '2026-07', '2026-08', '2026-09']

# Excel column -> (expected heading, journal_description, elimination_type, entity_scope)
COLUMNS = {
    16: ('business combination journal', 'BusinessCombination', 'ELIM-INVEST', 'GROUP'),
    17: ('elimination of investment in sub-malawi', 'InvestInMalawi', 'ELIM-INVEST', 'MALAWI'),
    18: ('elimination of malawi+ shareholder loan', 'MalawiShareholderLoan', 'ELIM-INTERCO', 'MALAWI'),
    19: ('elimination of investment in nigeria', 'InvestInNigeria', 'ELIM-INVEST', 'NIGERIA'),
    20: ('elimination of zaac group', 'ZAACGroup', 'ELIM-INVEST', 'ZAAC'),
    21: ('elimination of investment in zatl tz by zahl', 'InvestInZATL', 'ELIM-INVEST', 'ZATL'),
    22: ('elimination of investment in drc', 'InvestInDRC', 'ELIM-INVEST', 'DRC'),
    23: ('elimination of investment in zamara re-insurance brokers limited', 'InvestInZAMRE', 'ELIM-INVEST', 'ZAMRE'),
    24: ('elimination of investment in rwanda&nigeria 2025', 'InvestInRwandaNigeria2025', 'ELIM-INVEST', 'RWANDA'),
    25: ('elimination of investment in zamara mena', 'InvestInMENA', 'ELIM-INVEST', 'MENA'),
    26: ('currency translation difference between profit @avg and @ closing rate', 'CurrencyTransProfit', 'ADJ-FX', 'GROUP'),
    27: ('translation reserve', 'TranslationReserve', 'ADJ-FX', 'GROUP'),
    28: ('relocation of reserves', 'RelocationOfReserves', 'ADJ-RESERVE', 'GROUP'),
    29: ('prior to 2023 malawi losses taken up by shareholders', 'MalawiPre2023Losses', 'ADJ-RESERVE', 'MALAWI'),
    30: ('amortisation of goodwill', 'GoodwillAmortisation', 'ADJ-GOODWILL', 'GROUP'),
    31: ('rp matrix diff.', 'RPMatrixDiff', 'ADJ-OTHER', 'GROUP'),
    32: ('elimination of drc opening balance', 'DRCOpeningBalance', 'ADJ-OTHER', 'DRC'),
    33: ('eliminate intercompany transactions', 'IntercoTransactions', 'ELIM-INTERCO', 'GROUP'),
    34: ('balances', 'IntercoBalances', 'ELIM-INTERCO', 'GROUP'),
}
END_COLUMN = (35, 'total consolidated')     # must follow the last journal

# client Categories label -> statement_line_code
CATEGORY = {
    'share capital': 'share_capital',
    'translation reserve': 'translation_reserve',
    'retained earnings': 'retained_earnings',
    'non-controlling interests': 'non_controlling_interests',
    'investment in subsidiary': 'investment_in_subsidiary',
    'intangible assets - goodwill': 'goodwill',
    'trade and other payables': 'trade_and_other_payables',
    'other receivables - related parties': 'due_from_to_related_parties',
}
# 'Income Statement-*' rows: keyed by the consolidated account number instead
PL_ACCOUNT = {
    '1080/000': 'other_income',          # Other Income
    '3510/200': 'management_expense',    # Management expenses
}


def norm(s):
    return re.sub(r'\s+', ' ', str(s or '').strip().lower())


def heading(rows, c):
    i = c - 1
    parts = [rows[3][i] if i < len(rows[3]) else None, rows[4][i] if i < len(rows[4]) else None]
    return norm(' '.join(str(p) for p in parts if p and str(p).strip()))


def pack_path(period):
    return os.path.join(PACKS, next(fn for p, _, fn in R.MONTH_FILES if p == period))


def extract(period, sl_codes):
    wb = openpyxl.load_workbook(pack_path(period), read_only=True, data_only=True)
    rows = list(wb[TAB].iter_rows(values_only=True))
    wb.close()
    if norm(rows[3][14]) != 'total':
        sys.exit(f'{period}: expected the entity total in column O, found {rows[3][14]!r}')
    for c, (want, *_r) in COLUMNS.items():
        got = heading(rows, c)
        if got != want:
            sys.exit(f'{period}: column {get_column_letter(c)} heading is {got!r}, expected {want!r}. '
                     'The layout has changed - update COLUMNS deliberately.')
    if heading(rows, END_COLUMN[0]) != END_COLUMN[1]:
        sys.exit(f'{period}: expected {END_COLUMN[1]!r} in column {get_column_letter(END_COLUMN[0])}')

    audit, checks, agg = [], [], collections.defaultdict(float)
    for ri, r in enumerate(rows[FIRST_DATA_ROW - 1:], start=FIRST_DATA_ROW):
        cat, acct, name = r[0], (str(r[1]).strip() if r[1] is not None else ''), r[2]
        for c in COLUMNS:
            v = r[c - 1] if c - 1 < len(r) else None
            if not isinstance(v, (int, float)) or abs(v) < 0.005:
                continue
            if cat is None or not str(cat).strip():
                checks.append((period, get_column_letter(c), ri, round(v, 2)))
                continue
            nc = norm(cat)
            if nc.startswith('income statement'):
                code = PL_ACCOUNT.get(acct)
                if code is None:
                    sys.exit(f'{period} {get_column_letter(c)}{ri}: P&L account {acct!r} ({name!r}) is not in '
                             'PL_ACCOUNT - decide its statement line and add it.')
            else:
                code = CATEGORY.get(nc)
                if code is None:
                    sys.exit(f'{period} {get_column_letter(c)}{ri}: Categories label {cat!r} is not in CATEGORY.')
            if code not in sl_codes:
                sys.exit(f'{code!r} is not a statement_line_code')
            agg[(c, code)] += v
            audit.append(dict(period=period, journal_id=f'ELIM-{period}-{c}', column=get_column_letter(c),
                              heading=COLUMNS[c][1], excel_row=ri, category=str(cat).strip(), account=acct,
                              account_name=str(name or '').strip(), amount_kes=round(v, 2),
                              statement_line_code=code))
    out = []
    for (c, code), v in sorted(agg.items()):
        v = round(v, 2)
        if abs(v) < 0.005:
            continue
        _, desc, etype, scope = COLUMNS[c]
        out.append(dict(journal_id=f'ELIM-{period}-{c}', period=period, journal_description=desc,
                        elimination_type=etype, entity_scope=scope, statement_line_code=code,
                        statement_type=sl_codes[code],
                        debit_kes=f'{v:.2f}' if v > 0 else '0', credit_kes=f'{-v:.2f}' if v < 0 else '0',
                        posted='Y', notes=f'{TAB} col {get_column_letter(c)}: {etype}'))
    return out, audit, checks


def net(rows):
    return sum(float(r['debit_kes'] or 0) - float(r['credit_kes'] or 0) for r in rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--periods', nargs='+', default=DEFAULT_PERIODS)
    ap.add_argument('--write', action='store_true')
    a = ap.parse_args()

    sl_codes = {r['statement_line_code']: r['statement_type'] for r in csv.DictReader(open(SL))}
    with open(SEED, newline='') as fh:
        rd = csv.DictReader(fh)
        fields = rd.fieldnames
        existing = list(rd)

    new, audit, checks = [], [], []
    for p in a.periods:
        rows, au, ck = extract(p, sl_codes)
        new += rows
        audit += au
        checks += ck

    # ---- report
    print(f"{'period':8} {'journals':>8} {'rows':>5} {'debits':>18} {'credits':>18} {'net':>8}")
    for p in a.periods:
        pr = [r for r in new if r['period'] == p]
        d = sum(float(r['debit_kes']) for r in pr)
        c = sum(float(r['credit_kes']) for r in pr)
        print(f"{p:8} {len({r['journal_id'] for r in pr}):>8} {len(pr):>5} {d:>18,.2f} {c:>18,.2f} {d - c:>8.2f}")
    print('\nJournals that do not net to nil (the client column itself; not plugged):')
    byj = collections.defaultdict(list)
    for r in new:
        byj[r['journal_id']].append(r)
    for j, rr in byj.items():
        if abs(net(rr)) > 0.005:
            print(f'  {j:18} {rr[0]["journal_description"]:26} {net(rr):>10.2f}')
    print('\nClient column-check rows (reported, not posted):', checks or 'none')

    old = collections.defaultdict(float)
    for r in existing:
        if r['period'] in a.periods:
            old[(r['journal_id'], r['statement_line_code'])] += float(r['debit_kes'] or 0) - float(r['credit_kes'] or 0)
    nw = collections.defaultdict(float)
    for r in new:
        nw[(r['journal_id'], r['statement_line_code'])] += float(r['debit_kes']) - float(r['credit_kes'])
    seeded = {r['period'] for r in existing} & set(a.periods)
    def per(j):
        return '-'.join(j.split('-')[1:3])
    diffs = [(k, old.get(k, 0.0), nw.get(k, 0.0)) for k in sorted(set(old) | set(nw))
             if per(k[0]) in seeded and abs(old.get(k, 0.0) - nw.get(k, 0.0)) > 0.005]
    print(f'\nAgainst the existing seed, for periods it already held ({", ".join(sorted(seeded)) or "none"}): '
          f'{len(diffs)} (journal, line) differences')
    for (j, code), o, n in diffs:
        print(f'  {j:18} {code:30} seed {o:>18,.2f}  pack {n:>18,.2f}')

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, 'elimination_extract_audit.csv'), 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=list(audit[0].keys()))
        w.writeheader()
        w.writerows(audit)
    if not a.write:
        print('\nDRY RUN - seed not written. Audit in Scripts/out/elimination_extract_audit.csv')
        return
    keep = [r for r in existing if r['period'] not in a.periods]
    with open(SEED, 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in sorted(keep + new, key=lambda r: (r['period'], int(r['journal_id'].rsplit('-', 1)[1]),
                                                   r['statement_line_code'])):
            w.writerow({k: r.get(k, '') for k in fields})
    print(f'\nWROTE {SEED}: {len(keep)} rows kept, {len(new)} written. '
          'Next: dbt seed --select elimination_journal --full-refresh && dbt build')


if __name__ == '__main__':
    main()
