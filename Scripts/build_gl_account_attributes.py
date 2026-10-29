#!/usr/bin/env python3
"""
build_gl_account_attributes.py — split the chart of accounts in two.

Why
---
Until October the whole chart came from `seeds/bronze/gl_account_*.csv`, which
`reseed_from_packs.py` rebuilds from the monthly packs. Once the trial balance
moved to the `intake` schema that became the only reason the reseed still had
to run every month: a new account needed a `gl_account` row or it would land
with a null name.

But the chart is really two different things bolted together:

  * **which accounts exist, and what they are called** — this changes every
    month, and `intake.tb_snapshot` already carries it (the code and the
    client's own description are on every row);

  * **how an account is classified** — `Account_Category`, `Income_Balance`,
    `Debit_Credit`. This does *not* change monthly. It is reference data, and
    half of it predates the packs: only Nigeria's tab carries a Category
    column, so the 50% of `Account_Category` and 82% of `Income_Balance` that
    are populated came from an earlier, richer extraction and have been carried
    forward ever since by `merge_gl_account`'s keep-existing-rows behaviour.

So this script lifts the second half out into a reference seed, which
`stg_gl_account` then joins onto the account list it derives from intake. New
accounts get their name automatically; classifying one is a deliberate edit to
a small reviewable file, and nothing breaks if nobody makes it.

It also cleans up on the way through: fifteen ZATL codes carry leading,
trailing or non-breaking spaces (` B65290 `, `B55340\\xa0`). Those rows are dead
— the trial balance's own codes are stripped, so they can never join — and
Postgres treats them as distinct keys, which is the only reason the chart's
uniqueness test passes. Codes are stripped here and the collisions resolved.

Usage
-----
    python Scripts/build_gl_account_attributes.py            # dry run
    python Scripts/build_gl_account_attributes.py --write

Re-run only if the classification changes. It is NOT part of the monthly
routine — that is the whole point.
"""
import argparse
import collections
import csv
import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.normpath(os.path.join(HERE, ".."))
BRONZE = os.path.join(PROJECT, "seeds", "bronze")
REF = os.path.join(PROJECT, "seeds", "reference")
OUT = os.path.join(REF, "gl_account_attributes.csv")

FIELDS = ["company_name", "local_account_no", "account_category",
          "income_balance", "debit_credit", "source_name", "note"]

# seed suffix -> the Company_Name the models use. Mirrors stg_gl_account's
# union, including Uganda, which is equity-accounted and absent from intake.
ENTITY = {
    "zaac": "ZAAC", "zarib": "ZARIB", "zamre": "ZAMRE", "zhl": "ZHL",
    "zatl": "ZATL", "c_p": "C&P", "mena": "MENA", "malawi": "MALAWI",
    "nigeria": "NIGERIA", "rwanda": "RWANDA", "drc": "DRC",
    "uganda_assoc": "UGANDA",
}


def norm_code(value: str | None) -> str:
    """Strip the code, including non-breaking spaces.

    `str.strip()` already removes \\xa0 in Python 3, which is precisely why the
    pollution is invisible from Python and visible in Postgres.
    """
    return re.sub(r"\s+", " ", (value or "").replace("\xa0", " ")).strip()


def build():
    rows_out = []
    stats = collections.Counter()
    collisions = []

    for path in sorted(glob.glob(os.path.join(BRONZE, "gl_account_*.csv"))):
        suffix = os.path.basename(path)[len("gl_account_"):-len(".csv")]
        company = ENTITY.get(suffix)
        if company is None:
            print(f"  !! unknown chart seed {os.path.basename(path)} — skipped")
            continue

        # code -> the row we keep. Where stripping collapses two codes into
        # one, prefer the row carrying a classification; a polluted row with no
        # classification is simply noise.
        best: dict[str, dict] = {}
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for raw in csv.DictReader(fh):
                code = norm_code(raw.get("G_L_Account_No"))
                if not code:
                    continue
                stats["rows_read"] += 1
                if code != (raw.get("G_L_Account_No") or ""):
                    stats["codes_cleaned"] += 1

                category = (raw.get("Account_Category") or "").strip()
                income_balance = (raw.get("Income_Balance") or "").strip()
                debit_credit = (raw.get("Debit_Credit") or "").strip()
                richness = sum(1 for v in (category, income_balance, debit_credit) if v)

                candidate = {
                    "company_name": company,
                    "local_account_no": code,
                    "account_category": category,
                    "income_balance": income_balance,
                    "debit_credit": debit_credit,
                    "source_name": (raw.get("Name") or "").strip(),
                    "note": "",
                    "_richness": richness,
                }
                prior = best.get(code)
                if prior is None:
                    best[code] = candidate
                else:
                    stats["collisions"] += 1
                    keep, drop = ((candidate, prior) if richness > prior["_richness"]
                                  else (prior, candidate))
                    keep["note"] = (
                        "Code collided after whitespace was stripped; kept the "
                        f"better-classified row and dropped {drop['source_name']!r}"
                    ).strip()
                    collisions.append((company, code, keep["source_name"],
                                       drop["source_name"]))
                    best[code] = keep

        for code, row in best.items():
            row.pop("_richness", None)
            # Only carry a row that actually says something. An account with no
            # classification is better represented by its absence: the model
            # left-joins, so a missing row simply leaves the columns null.
            if row["account_category"] or row["income_balance"] or row["debit_credit"]:
                rows_out.append(row)
                stats["kept"] += 1
            else:
                stats["dropped_empty"] += 1

    rows_out.sort(key=lambda r: (r["company_name"], r["local_account_no"]))
    return rows_out, stats, collisions


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true",
                    help="write the seed (default is a dry run)")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args(argv)

    rows, stats, collisions = build()

    print(f"chart rows read            : {stats['rows_read']}")
    print(f"  codes needing a strip    : {stats['codes_cleaned']}")
    print(f"  collisions after strip   : {stats['collisions']}")
    print(f"  carried (classified)     : {stats['kept']}")
    print(f"  dropped (nothing to say) : {stats['dropped_empty']}")
    by_company = collections.Counter(r["company_name"] for r in rows)
    print("\nclassified accounts per entity:")
    for company, n in sorted(by_company.items()):
        print(f"    {company:8} {n:5}")
    if collisions:
        print("\ncollisions resolved:")
        for company, code, kept, dropped in collisions:
            print(f"    {company:8} {code:12} kept {kept!r}, dropped {dropped!r}")

    if not args.write:
        print(f"\nDRY RUN — nothing written. Re-run with --write to create "
              f"{os.path.relpath(args.out, PROJECT)}.")
        return 0

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nWROTE {len(rows)} rows to {os.path.relpath(args.out, PROJECT)}")
    print("Next: dbt seed --select gl_account_attributes && dbt build")
    return 0


if __name__ == "__main__":
    sys.exit(main())
