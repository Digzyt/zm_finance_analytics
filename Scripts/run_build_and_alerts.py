#!/usr/bin/env python
"""run_build_and_alerts.py — the unattended routine: build, then send the alerts.

Meant to be started by a scheduler (cron on the server, Windows Task Scheduler,
or the intake app after an upload), so nobody has to remember the second step:

    1. dbt build                      (or --selector, e.g. after_tb_upload)
    2. Scripts/send_dq_alerts.py      (--send, or a dry run with --dry-run)

If the build itself fails, the alerts are not sent (they would compare stale
results); instead a short failure notice goes to DQ_ALERT_ADMIN, so a broken
build is never silent. Warnings in the build (failing data checks) are normal:
they are what the alerts report.

Only one run at a time: a second start while a run is going exits at once. Each
run writes a log to logs/scheduled/ (git-ignored).

SETTINGS (environment variables; passwords are never printed or written)
    PG_PASSWORD        database password, as dbt uses it
    DQ_SMTP_USER       sending mailbox, e.g. dylan.gathia@qivolabs.com
    DQ_SMTP_PASSWORD   its Zoho app-specific password
    DQ_ALERT_ADMIN     who gets a failure notice (default: DQ_SMTP_USER)
    DBT_TARGET         dbt target to build (default finance_pg)
    DBT_PROFILES_DIR   where profiles.yml lives, if not the default

ONLY WHEN SOMETHING CHANGED (--if-changed)
The app and the warehouse share only tables: nothing in the app calls dbt. With
--if-changed the runner first asks the database whether anything landed since
the last build started, and exits in a second if not:

    intake.tb_upload_event     a pack uploaded, published or withdrawn
    intake.account_map         a mapping created, edited or deleted
    the 14 reference tables    FX, tax, budget, ... created, edited or deleted

"The last build" is the latest row in data_quality.dq_run_log whatever its
outcome, so a build that keeps failing is not retried every few minutes; the
next change, or a run without --if-changed, tries again. This is what a
scheduler runs every 15 minutes; on Fabric the same query becomes the first
step of a Data Factory pipeline.

USAGE
    python Scripts/run_build_and_alerts.py                       # full build, real send
    python Scripts/run_build_and_alerts.py --if-changed          # build only if new data landed
    python Scripts/run_build_and_alerts.py --check-only          # say whether a build is due, do nothing
    python Scripts/run_build_and_alerts.py --selector after_tb_upload
    python Scripts/run_build_and_alerts.py --dry-run             # build, alerts as files only

SCHEDULING EXAMPLES
    cron, every 15 minutes, building only when something changed:
        */15 * * * *  cd /opt/zm_finance_analytics && .venv/bin/python Scripts/run_build_and_alerts.py --if-changed
    cron, nightly at 02:00 EAT (server clock in UTC):
        0 23 * * *  cd /opt/zm_finance_analytics && .venv/bin/python Scripts/run_build_and_alerts.py
    Windows Task Scheduler, nightly at 02:00:
        schtasks /Create /TN "ZM DQ build and alerts" /SC DAILY /ST 02:00 ^
          /TR "C:\\zm_finance_analytics\\.venv\\Scripts\\python.exe C:\\zm_finance_analytics\\Scripts\\run_build_and_alerts.py"
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
from email.message import EmailMessage

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(REPO, "logs", "scheduled")
LOCK = os.path.join(LOG_DIR, "run.lock")
LOCK_STALE_HOURS = 6          # a lock older than this is from a crashed run

# The app-owned reference tables (macros/reference_source.sql) plus the map.
# Each carries created_at / updated_at / deleted_at, readable by the build login.
CHANGE_TABLES = ["account_map", "entity", "statement_line", "report_line", "report_line_map",
                 "gl_account_attributes", "fx_rate", "tax_rate", "budget", "budget_subsidiary",
                 "tb_accrual", "manual_accruals", "manual_pl_adjustments", "elimination_journal",
                 "bad_debt_provision"]


def db_connect():
    """Read-only connection with the same settings send_dq_alerts.py uses."""
    import psycopg2
    pw = os.environ.get("PG_PASSWORD")
    if not pw:
        sys.exit("PG_PASSWORD is not set in this shell. It is the same variable dbt uses.")
    conn = psycopg2.connect(host=os.environ.get("PGHOST", "34.237.110.36"),
                            port=int(os.environ.get("PGPORT", "5432")),
                            user=os.environ.get("PGUSER", "dylangathia"), password=pw,
                            dbname=os.environ.get("PGDATABASE", "finance"), connect_timeout=30)
    conn.set_session(readonly=True)
    return conn


def change_status(conn):
    """-> (due, reason). Due when anything in intake changed after the last build started."""
    cur = conn.cursor()
    cur.execute("select max(started_at) from data_quality.dq_run_log where command = 'build'")
    last_build = cur.fetchone()[0]
    changes = []
    cur.execute("select max(occurred_at) from intake.tb_upload_event")
    changes.append(("a pack upload", cur.fetchone()[0]))
    for t in CHANGE_TABLES:
        try:
            cur.execute(f"select greatest(max(created_at), max(updated_at), max(deleted_at)) from intake.{t}")
            changes.append((f"intake.{t}", cur.fetchone()[0]))
        except Exception:                                # a table the app has not created yet
            conn.rollback()
    changes = [(what, when) for what, when in changes if when is not None]
    if last_build is None:
        return True, "no build recorded yet"
    newer = sorted((when, what) for what, when in changes if when > last_build)
    if not newer:
        latest = max((when for _, when in changes), default=None)
        return False, f"nothing changed since the last build ({last_build:%d %b %H:%M} UTC; latest change {latest:%d %b %H:%M} UTC)" \
            if latest else "nothing changed since the last build"
    whats = sorted({what for _, what in newer})
    return True, (f"changes since the last build ({last_build:%d %b %H:%M} UTC) in {', '.join(whats)}; "
                  f"latest {newer[-1][0]:%d %b %H:%M} UTC")


def acquire_lock():
    os.makedirs(LOG_DIR, exist_ok=True)
    if os.path.exists(LOCK):
        age_h = (dt.datetime.now().timestamp() - os.path.getmtime(LOCK)) / 3600
        if age_h < LOCK_STALE_HOURS:
            return False
        os.remove(LOCK)                                   # left by a crashed run
    with open(LOCK, "x", encoding="utf-8") as f:
        f.write(f"{os.getpid()} {dt.datetime.now().isoformat(timespec='seconds')}\n")
    return True


def run(cmd, log):
    """Run a command, copying its output to the log; returns (exit code, last lines)."""
    log.write(f"\n$ {' '.join(cmd)}\n")
    log.flush()
    p = subprocess.run(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace")
    log.write(p.stdout)
    log.write(f"[exit {p.returncode}]\n")
    log.flush()
    return p.returncode, p.stdout.strip().splitlines()[-25:]


def notify_failure(step, tail, log_path):
    """Short email to the admin when the build or the alert step fails."""
    sys.path.insert(0, os.path.join(REPO, "Scripts"))
    import send_dq_alerts as A                            # reuses its mail settings
    s = A.smtp_settings()
    admin = os.environ.get("DQ_ALERT_ADMIN") or s["user"]
    msg = EmailMessage()
    msg["From"], msg["To"] = s["sender"], admin
    msg["Subject"] = f"Finance data build: {step} failed, {dt.datetime.now():%d %b %Y %H:%M}"
    msg.set_content(f"The scheduled run stopped at: {step}.\n"
                    f"No data quality alerts were sent for this run.\n\n"
                    f"Last lines of output:\n\n" + "\n".join(tail) +
                    f"\n\nFull log on the machine that ran it: {log_path}\n")
    server = A.smtp_connect(s)
    try:
        server.send_message(msg)
    finally:
        server.quit()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--selector", help="build only this selector (default: full dbt build)")
    ap.add_argument("--dry-run", action="store_true", help="write the alerts as files, send nothing")
    ap.add_argument("--if-changed", action="store_true",
                    help="build only if a pack, mapping or reference data changed since the last build")
    ap.add_argument("--check-only", action="store_true",
                    help="say whether a build is due, and do nothing else")
    args = ap.parse_args()

    reason = "run without --if-changed"
    if args.if_changed or args.check_only:
        try:
            conn = db_connect()
            try:
                due, reason = change_status(conn)
            finally:
                conn.close()
        except Exception as e:                           # unreachable DB: say so, no notice spam
            print(f"Could not check for changes: {type(e).__name__}: {str(e).strip()[:200]}")
            return 1
        print(("Build due: " if due else "No build: ") + reason)
        if args.check_only or not due:
            return 0

    if not acquire_lock():
        print("Another run is still going (logs/scheduled/run.lock). Exiting.")
        return 0
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = os.path.join(LOG_DIR, f"run_{stamp}.log")
    try:
        with open(log_path, "w", encoding="utf-8") as log:
            log.write(f"Scheduled run {stamp}\nWhy: {reason}\n")
            target = os.environ.get("DBT_TARGET", "finance_pg")
            build = ["dbt", "build", "--target", target]
            if args.selector:
                build += ["--selector", args.selector]
            if os.environ.get("DBT_PROFILES_DIR"):
                build += ["--profiles-dir", os.environ["DBT_PROFILES_DIR"]]
            code, tail = run(build, log)
            if code != 0:                                 # an error, not a failing data check
                log.write("\nBuild failed; alerts not sent.\n")
                if not args.dry_run:
                    notify_failure("dbt build", tail, log_path)
                print(f"Build failed. Log: {log_path}")
                return 1

            alerts = [sys.executable, os.path.join("Scripts", "send_dq_alerts.py"),
                      "--out", os.path.join("Scripts", "out", "dq_alerts")]
            if not args.dry_run:
                alerts.append("--send")
            code, tail = run(alerts, log)
            if code != 0:
                if not args.dry_run:
                    notify_failure("sending the alerts", tail, log_path)
                print(f"Alerts step failed. Log: {log_path}")
                return 1
        print(f"Done. Log: {log_path}")
        return 0
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
