#!/usr/bin/env python
"""export_layer_recon.py — dump the layer-by-layer reconciliation to CSV.

WHY THIS EXISTS
---------------
Neither the assistant's cloud container nor the device's Linux shell has a
network route to the reporting database (the device VM returns "Network is
unreachable"; the container's egress is HTTPS-proxied and 5432 is closed). That
is a routing fact, not a credentials one -- no password changes it. So the way
to get real model output reviewed is to run this here and leave the CSVs in the
workspace, where they can be read like any other file.

IT NEVER PRINTS OR WRITES THE PASSWORD. It reads PG_PASSWORD from the
environment, the same variable dbt uses, and passes it straight to the driver.

USAGE (from the datamodel/ folder, with the venv active -- dbt-postgres already
provides psycopg2, so there is nothing to install):

    python Scripts/export_layer_recon.py
    python Scripts/export_layer_recon.py --out ../Internal/recon_out --periods 2026-08 2026-09

Writes one CSV per query into the output folder, plus _manifest.csv recording
what ran, how many rows came back, and any query that failed.
"""
from __future__ import annotations
import argparse, csv, os, sys, datetime as dt

HOST = os.environ.get("PGHOST", "34.237.110.36")
PORT = int(os.environ.get("PGPORT", "5432"))
USER = os.environ.get("PGUSER", "donaldyegon")
DB   = os.environ.get("PGDATABASE", "finance")

Q: dict[str, str] = {}

Q["01_active_uploads"] = """
select to_char(u.period,'YYYY-MM') as period, u.status, u.source_filename,
       u.uploaded_by, u.uploaded_at, count(s.snapshot_id) as rows_landed
from intake.tb_upload u
left join intake.tb_snapshot s on s.upload_id = u.upload_id
group by 1,2,3,4,5 order by 1,2
"""

Q["02_L1_intake"] = """
select to_char(period,'YYYY-MM') as period, entity_code, min(currency) as ccy,
       count(*) as source_rows,
       count(distinct account_code_resolved) as accounts,
       round((sum(ledger_amount_local))::numeric,2) as ledger_lcy,
       round((sum(coalesce(accruals_local,0)))::numeric,2) as accruals_in_pack_lcy,
       round((sum(abs(coalesce(accruals_local,0))))::numeric,2) as accruals_gross_lcy
from intake.v_tb_snapshot_active
group by 1,2 order by 1,2
"""

Q["03_L2_stg_tb_snapshot"] = """
select period, "Company_Name" as entity_code, count(*) as accounts,
       round((sum("Amount"))::numeric,2) as amount_lcy,
       round((sum("Debit_Amount")-sum("Credit_Amount"))::numeric,2) as dr_less_cr
from staging.stg_tb_snapshot
group by 1,2 order by 1,2
"""

Q["04_L3_rpt_subsidiary_tb"] = """
select period, company_name, min(functional_ccy) as ccy, count(*) as accounts,
       count(*) filter (where statement_line_code is null) as unmapped_accounts,
       round((sum(amount_local))::numeric,2) as amount_lcy,
       round((sum(amount_local) filter (where statement_line_code is not null))::numeric,2) as mapped_lcy,
       round((sum(amount_local) filter (where statement_line_code is null))::numeric,2) as unmapped_lcy,
       round((sum(accruals_local))::numeric,2) as accruals_lcy,
       round((sum(amount_after_accruals_local))::numeric,2) as after_accruals_lcy,
       round((sum(amount_kes))::numeric,2) as amount_kes,
       round((sum(amount_kes) filter (where statement_line_code is null))::numeric,2) as unmapped_kes,
       count(*) filter (where statement_line_code is null and coalesce(fx_rate_applied,1)=1
                        and functional_ccy <> 'KES') as unmapped_untranslated_rows
from subsidiary.rpt_subsidiary_tb
group by 1,2 order by 1,2
"""

Q["05_L4_fct_trial_balance"] = """
select period, company_name, statement_type, category_l1,
       count(*) as lines,
       round((sum(amount_local))::numeric,2) as amount_lcy,
       round((sum(amount_kes))::numeric,2) as amount_kes
from core.fct_trial_balance
group by 1,2,3,4 order by 1,2,3,4
"""

Q["06_L4_derived_rows"] = """
select period, company_name, statement_line_code,
       round((sum(amount_local))::numeric,2) as amount_lcy,
       round((sum(amount_kes))::numeric,2) as amount_kes
from core.fct_trial_balance
where statement_line_code in ('net_profit','translation_reserve','taxation','tax_recoverable')
group by 1,2,3 order by 1,2,3
"""

Q["07_unmapped_detail"] = """
select period, company_name, local_account_no, description,
       round((amount_local)::numeric,2) as amount_lcy, round((amount_kes)::numeric,2) as amount_kes,
       fx_rate_applied, functional_ccy
from subsidiary.rpt_subsidiary_tb
where statement_line_code is null
order by period, company_name, abs(amount_local) desc
"""

Q["08_L5_statements"] = """
select period, company_name, 'SCI' as statement, count(*) as lines,
       round((sum(amount_kes))::numeric,2) as amount_kes
from subsidiary.rpt_subsidiary_sci group by 1,2,3
union all
select period, company_name, 'SFP', count(*), round((sum(amount_kes))::numeric,2)
from subsidiary.rpt_subsidiary_sfp group by 1,2,3
order by 1,2,3
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="../Internal/recon_out")
    ap.add_argument("--periods", nargs="*", default=[])
    args = ap.parse_args()

    pw = os.environ.get("PG_PASSWORD")
    if not pw:
        print("PG_PASSWORD is not set in this shell. It is the same variable dbt uses.",
              file=sys.stderr)
        return 2
    try:
        import psycopg2
    except ImportError:
        print("psycopg2 not importable — activate the datamodel venv (dbt-postgres ships it).",
              file=sys.stderr)
        return 2

    os.makedirs(args.out, exist_ok=True)
    conn = psycopg2.connect(host=HOST, port=PORT, user=USER, password=pw,
                            dbname=DB, connect_timeout=15)
    manifest = []
    with conn, conn.cursor() as cur:
        for name, sql in Q.items():
            if args.periods and name not in ("01_active_uploads",):
                sql = f"select * from ({sql}) z where period in (" + \
                      ",".join("'%s'" % p for p in args.periods) + ")"
            path = os.path.join(args.out, name + ".csv")
            try:
                cur.execute(sql)
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                with open(path, "w", newline="", encoding="utf-8") as fh:
                    w = csv.writer(fh); w.writerow(cols); w.writerows(rows)
                manifest.append((name, len(rows), "ok", ""))
                print(f"  {name:28s} {len(rows):6d} rows -> {path}")
            except Exception as ex:                       # noqa: BLE001
                conn.rollback()
                manifest.append((name, 0, "FAILED", f"{type(ex).__name__}: {ex}"))
                print(f"  {name:28s} FAILED  {type(ex).__name__}: {ex}", file=sys.stderr)
    with open(os.path.join(args.out, "_manifest.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["query", "rows", "status", "error"])
        w.writerows(manifest)
        w.writerow([]); w.writerow(["exported_at", dt.datetime.now().isoformat(timespec="seconds")])
        w.writerow(["host", HOST]); w.writerow(["database", DB]); w.writerow(["user", USER])
    print(f"\nDone. {sum(1 for m in manifest if m[2]=='ok')}/{len(manifest)} queries exported to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
