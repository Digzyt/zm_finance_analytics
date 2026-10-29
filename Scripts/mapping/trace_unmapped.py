#!/usr/bin/env python3
"""trace_unmapped.py - follow each unmapped account through the client's own formula chain.

For an account with no account_map row, the question is whether the client's own
statements carry it, and on which line:

    SCI / SFP Detailed  ->  KES consolidated TB  ->  TB Local Currency  ->  entity TB tab

Two steps, because loading a pack with formulas and values takes most of a minute:

    python Scripts/mapping/trace_unmapped.py scan --period 2026-08
    python Scripts/mapping/trace_unmapped.py scan --period 2026-09
    python Scripts/mapping/trace_unmapped.py report --period 2026-09 --packs 2026-08 2026-09

`scan` writes Scripts/out/chain_<period>.json: for every source-tab account, the
statement lines whose formulas reach it (with the line's breadth), the KES
consolidated TB rows that pick it up (with the client's Categories label and the
KES value), and its source tab row. `report` takes the accounts unmapped at
--period (computed exactly as build_ingest_exceptions.py does), looks each one up
in the scanned packs, and classifies it:

    CHAIN            a SCI/SFP Detailed line reaches it - the client's own assignment
    CATEGORY_ONLY    on KES consolidated TB with a Categories label, but no statement
                     line references that row
    KES_ONLY         on KES consolidated TB with no Categories label and no line
    NOT_CONSOLIDATED on the entity tab but never picked up by KES consolidated TB -
                     the client's statements do not carry it at all
    NOT_IN_PACK      not on the entity tab in the scanned packs

Uses chain.py unchanged, and derive_map.py's label_to_code / CATEGORY_MAP so a
proposed code means exactly what it would mean in a full re-derivation.
"""
import argparse
import collections
import csv
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
DM = os.path.dirname(SCRIPTS)
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, os.path.dirname(DM))

import packlib as P            # noqa: E402
import chain as CH             # noqa: E402

OUT = os.path.join(SCRIPTS, 'out')
PACKS = os.path.join(os.path.dirname(DM), 'Finance Templates', '2026 TBs', 'Consolidated Accounts')


def pack_file(period):
    import reseed_from_packs as R
    return os.path.join(PACKS, next(fn for p, _, fn in R.MONTH_FILES if p == period))


def k2s(key):
    return '\x1f'.join(key)


def s2k(s):
    return tuple(s.split('\x1f'))


# ----------------------------------------------------------------------- scan

def scan(period):
    pk = CH.load(pack_file(period), period)
    line_accounts, cats, reported, raw_desc = pk.build()

    lines = collections.defaultdict(list)          # acct -> [(which, label, breadth)]
    for (co, which, label), accts in line_accounts.items():
        breadth = len(set(accts))
        for sc, nd in set(accts):
            lines[(co, sc, nd)].append((which, label, breadth))

    kes = collections.defaultdict(list)            # acct -> [(row, category, label, kes_value)]
    ws = pk.wbV[CH.KES_TAB]
    for r in range(1, ws.max_row + 1):
        cat = ws.cell(r, 1).value
        lab = ws.cell(r, 2).value
        for co, col in pk.ecols.get(CH.KES_TAB, {}).items():
            for t, rw in pk.kes_accounts(r, co):
                acc = pk._src.get((t, rw))
                if acc:
                    val = pk.v(CH.KES_TAB, r, col)
                    kes[(co, acc[0] or '', P.norm(acc[1]))].append(
                        (r, (cat or '').strip() if isinstance(cat, str) else '',
                         (lab or '').strip() if isinstance(lab, str) else str(lab or ''),
                         float(val) if isinstance(val, (int, float)) else None))

    # which KES rows does any statement line reference at all
    referenced_kes = set()
    for which in ('SCI', 'SFP'):
        tab, stl, ecols = pk.statement_lines(which)
        if tab is None:
            continue
        for r, label, group in stl:
            for co, c in ecols.items():
                for sheet, rc, rr in CH.ext_refs(pk.f(tab, r, c)):
                    if sheet == CH.KES_TAB:
                        referenced_kes.add((co, rr))

    src = {}
    for (t, rw), (code, desc) in pk._src.items():
        co = CH.TAB2CO[t]
        src[(co, code or '', P.norm(desc))] = (t, rw, desc)
    pk.close()

    out = {'period': period,
           'lines': {k2s(k): v for k, v in lines.items()},
           'kes': {k2s(k): v for k, v in kes.items()},
           'cats': {k2s(k): v for k, v in cats.items()},
           'src': {k2s(k): v for k, v in src.items()},
           'referenced_kes': [list(x) for x in referenced_kes]}
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f'chain_{period}.json')
    with open(path, 'w') as fh:
        json.dump(out, fh)
    print(f'{period}: {len(src)} source accounts, {len(lines)} reached by a statement line, '
          f'{len(kes)} on KES consolidated TB -> {path}')


# --------------------------------------------------------------------- report

def mena_code(raw):
    return 'MENA-' + hashlib.md5(raw.encode('utf-8')).hexdigest()[:10].upper()


def report(period, packs, out_csv):
    import derive_map as DMAP
    import build_ingest_exceptions as B
    by_label, _ = DMAP.load_statement_lines()

    D = B.load()
    C = B.compute(D, period)

    # assigned code -> pack keys (company, source_code, norm_desc), per period
    keys_for = collections.defaultdict(set)
    for r in csv.DictReader(open(os.path.join(SCRIPTS, 'reseed_audit.csv'))):
        if r['period'] in packs:
            keys_for[(r['entity'], r['assigned_code'])].add((r['entity'], r['source_code'] or '',
                                                            P.norm(r['description'])))
    scans = {}
    for p in packs:
        with open(os.path.join(OUT, f'chain_{p}.json')) as fh:
            j = json.load(fh)
        scans[p] = {
            'lines': {s2k(k): v for k, v in j['lines'].items()},
            'kes': {s2k(k): v for k, v in j['kes'].items()},
            'cats': {s2k(k): v for k, v in j['cats'].items()},
            'src': {s2k(k): v for k, v in j['src'].items()},
            'ref': {tuple(x) for x in j['referenced_kes']}}
        # MENA: pack keys carry no code; index by the hash of the raw description
        for k, (t, rw, raw) in list(scans[p]['src'].items()):
            if k[0] == 'MENA':
                keys_for[('MENA', mena_code(raw))].add(k)

    rows = []
    for u in C['unmapped']:
        acct = (u['entity'], u['code'])
        per = {}
        for p in packs:
            S = scans[p]
            ks = [k for k in keys_for.get(acct, ()) if k in S['src']]
            if not ks:
                per[p] = dict(verdict='NOT_IN_PACK')
                continue
            ln = [tuple(x) for k in ks for x in S['lines'].get(k, [])]
            kr = [tuple(x) for k in ks for x in S['kes'].get(k, [])]
            cat = next((S['cats'][k] for k in ks if k in S['cats']), '') or \
                next((x[1] for x in kr if x[1]), '')
            t, rw, raw = S['src'][ks[0]]
            if ln:
                ranked = sorted(ln, key=lambda x: (x[2], x[1]))     # narrowest line first
                cands = []
                for which, label, breadth in ranked:
                    code = DMAP.label_to_code(which, label, by_label)
                    if code and code not in [c for c, *_ in cands]:
                        cands.append((code, which, label, breadth))
                cat_code = DMAP.CATEGORY_MAP.get(P.norm(cat)) if cat else None
                pick = next((c for c in cands if c[0] == cat_code), cands[0] if cands else None)
                per[p] = dict(verdict='CHAIN' if pick else 'CHAIN_UNRESOLVED_LABEL',
                              code=pick[0] if pick else '',
                              line=f'{pick[1]} / {pick[2]}' if pick else '; '.join(f'{w} / {l}' for w, l, _ in ranked),
                              others='; '.join(f'{c} ({w} / {l}, spans {b})' for c, w, l, b in cands if c != (pick or [''])[0]),
                              category=cat, kes_rows=','.join(str(x[0]) for x in kr), src=f'{t}!{rw}')
            elif kr:
                cat_code = DMAP.CATEGORY_MAP.get(P.norm(cat)) if cat else None
                any_ref = any((u['entity'], x[0]) in S['ref'] for x in kr)
                per[p] = dict(verdict='CATEGORY_ONLY' if cat else 'KES_ONLY', code=cat_code or '',
                              line='(KES row referenced by a statement formula, but not resolved to it)'
                              if any_ref else '(no statement line references this KES row)',
                              category=cat, kes_rows=','.join(str(x[0]) for x in kr),
                              kes_label='; '.join(x[2] for x in kr), src=f'{t}!{rw}')
            else:
                per[p] = dict(verdict='NOT_CONSOLIDATED', src=f'{t}!{rw}')
        last = per[packs[-1]]
        prev = per[packs[0]] if len(packs) > 1 else {}
        agree = ''
        if len(packs) > 1 and last.get('code') and prev.get('code'):
            agree = 'Yes' if last['code'] == prev['code'] else 'NO'
        rows.append(dict(entity=u['entity'], account=u['code'], description=u['desc'], ccy=u['ccy'],
                         ytd_local=u['local'], ytd_kes=u['kes'], first_seen=u['first'],
                         **{f'{p}_{f}': per[p].get(f, '') for p in packs
                            for f in ('verdict', 'code', 'line', 'others', 'category', 'kes_rows', 'src')},
                         codes_agree=agree))
    flds = list(rows[0].keys())
    with open(out_csv, 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=flds)
        w.writeheader()
        w.writerows(rows)
    print('wrote', out_csv)
    v = collections.Counter(r[f'{packs[-1]}_verdict'] for r in rows)
    vb = collections.Counter(r[f'{packs[-1]}_verdict'] for r in rows if abs(r['ytd_kes']) > 0.004)
    print('all', dict(v))
    print('with balance', dict(vb))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest='cmd', required=True)
    s = sp.add_parser('scan')
    s.add_argument('--period', required=True)
    r = sp.add_parser('report')
    r.add_argument('--period', required=True)
    r.add_argument('--packs', nargs='+', required=True)
    r.add_argument('--out')
    a = ap.parse_args()
    if a.cmd == 'scan':
        scan(a.period)
    else:
        report(a.period, a.packs, a.out or os.path.join(OUT, f'unmapped_trace_{a.period}.csv'))


if __name__ == '__main__':
    main()
