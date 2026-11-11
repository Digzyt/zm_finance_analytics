#!/usr/bin/env python
"""send_dq_alerts.py — one data quality summary per person, after each build.

Reads data_quality.dq_alerts (built by dbt) and writes each recipient a short
summary of what changed in their area since the previous build:

    New          fails now, did not fail last build
    Worse        failed both times, and the gap grew
    Still open   High severity items that were already failing (count only)
    Fixed        failed last build, passes now (count only)

A recipient gets a summary only when they have something new or worse, so a
build with no new problems sends nothing. Who gets what is the
dq_alert_routing seed (placeholder recipients until the real owners are
agreed). Every summary written is recorded in alert_log.csv, and a recipient is
never sent the same build twice.

Each summary goes to the recipient, with the route's cc_email copied in.

THREE MODES
    (default)        dry run: each summary is written as an .eml file (opens in
                     Outlook) to the output folder; nothing is sent.
    --test-to ADDR   sends every summary to ADDR only, no cc, subject marked
                     [TEST]. For checking the mail account and the layout.
    --send           sends for real. Placeholder addresses (@example.com) are
                     never sent to: a route still on a placeholder is skipped
                     and listed, and a placeholder cc is dropped.

Sending uses SMTP with STARTTLS, configured by environment variables (the
password is never printed or written):
    DQ_SMTP_HOST      default smtppro.zoho.com (qivolabs.com mail is on Zoho)
    DQ_SMTP_PORT      default 587
    DQ_SMTP_USER      the sending mailbox, e.g. dylan.gathia@qivolabs.com
    DQ_SMTP_PASSWORD  a Zoho app-specific password for that mailbox
    DQ_ALERT_FROM     From header, default "Finance data checks <DQ_SMTP_USER>"
    DQ_REPORT_URL     the Power BI report link put in every summary; defaults
                      to the ZM Finance reports (--report-url overrides it)

Reads PG_PASSWORD from the environment, the same variable dbt uses. Never
prints or writes it. Read-only: it runs no write against the database.

USAGE
    python Scripts/send_dq_alerts.py
    python Scripts/send_dq_alerts.py --test-to you@zamara.co.ke
    python Scripts/send_dq_alerts.py --send --report-url https://...
    python Scripts/send_dq_alerts.py --input-csv saved_dq_alerts.csv     # re-render a saved extract
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import os
import re
import sys
from email.message import EmailMessage
from html import escape

HOST = os.environ.get("PGHOST", "34.237.110.36")
PORT = int(os.environ.get("PGPORT", "5432"))
USER = os.environ.get("PGUSER", "dylangathia")
DB = os.environ.get("PGDATABASE", "finance")

REPORT_URL = ("https://app.powerbi.com/groups/77239198-ebd2-43dc-bf6d-940f3f0872d0/reports/"
              "73e59bef-440a-4c44-bc7d-d2917e79d7aa/911d787e2c73c58b7171?experience=power-bi")
# ZM Finance reports, Home page. The Data Quality Control page is hidden in the
# published report, so a link to it does not open; switch to it once it is shown.
DRY_RUN_SENDER = "Finance data checks <finance.data.checks@example.com>"
MAX_UNITS_PER_CHECK = 10
SEVERITY_ORDER = {"High": 0, "Medium": 1, "Low": 2}
LOG_FIELDS = ["logged_at", "run_id", "built_at", "recipient_email", "recipient_name", "cc",
              "new", "worsened", "still_open_high", "resolved", "mode", "file", "error"]


def is_placeholder(addr):
    return addr.strip().lower().endswith("@example.com")


def split_addrs(value):
    return [a.strip() for a in re.split(r"[;,]", value or "") if a.strip()]


def smtp_settings():
    s = dict(host=os.environ.get("DQ_SMTP_HOST", "smtppro.zoho.com"), port=int(os.environ.get("DQ_SMTP_PORT", "587")),
             user=os.environ.get("DQ_SMTP_USER"), password=os.environ.get("DQ_SMTP_PASSWORD"))
    missing = [k for k in ("DQ_SMTP_USER", "DQ_SMTP_PASSWORD") if not os.environ.get(k)]
    if missing:
        sys.exit("Sending needs " + ", ".join(missing) + " set in this shell (see the top of this script).")
    s["sender"] = os.environ.get("DQ_ALERT_FROM") or f"Finance data checks <{s['user']}>"
    return s


def smtp_connect(s):
    import smtplib
    import ssl
    server = smtplib.SMTP(s["host"], s["port"], timeout=30)
    server.starttls(context=ssl.create_default_context())
    server.login(s["user"], s["password"])
    return server


def load_db():
    pw = os.environ.get("PG_PASSWORD")
    if not pw:
        sys.exit("PG_PASSWORD is not set in this shell. It is the same variable dbt uses.")
    import psycopg2
    conn = psycopg2.connect(host=HOST, port=PORT, user=USER, password=pw, dbname=DB,
                            connect_timeout=15)
    conn.set_session(readonly=True)
    with conn, conn.cursor() as cur:
        cur.execute("select * from data_quality.dq_alerts")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def load_csv(path):
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["triggers_alert"] = str(r.get("triggers_alert")).lower() in ("true", "t", "1")
    return rows


def fmt_num(x):
    if x in (None, ""):
        return ""
    try:
        return f"{float(x):,.2f}"
    except (TypeError, ValueError):
        return str(x)


def fmt_time(x):
    if not x:
        return "unknown"
    if isinstance(x, str):
        try:
            x = dt.datetime.fromisoformat(x)
        except ValueError:
            return x
    return x.strftime("%d %b %Y %H:%M")


def by_check(rows):
    """Group unit rows by check, highest severity first."""
    groups = collections.defaultdict(list)
    for r in rows:
        groups[r["test_id"]].append(r)
    return sorted(groups.items(),
                  key=lambda kv: (SEVERITY_ORDER.get(kv[1][0]["severity"], 0), kv[0]))


def unit_line(r, status):
    where = " ".join(x for x in (r.get("entity"), r.get("period")) if x)
    text = r.get("fail_reason") or r.get("unit_key")
    if status == "worsened":
        text += f" (was {fmt_num(r.get('previous_metric_value'))}, now {fmt_num(r.get('metric_value'))})"
    return f"{where}: {text}" if where else text


def render(name, rows, run, report_url):
    """Plain text and HTML bodies for one recipient."""
    seen, units = set(), []
    for r in rows:                         # one row per unit, even if two routes matched
        k = (r["test_id"], r["unit_key"])
        if k not in seen:
            seen.add(k)
            units.append(r)
    part = collections.defaultdict(list)
    for r in units:
        part[r["alert_status"]].append(r)
    high_open = [r for r in part["ongoing"] if r["severity"] == "High"]
    counts = dict(new=len(part["new"]), worsened=len(part["worsened"]),
                  still_open_high=len(high_open), resolved=len(part["resolved"]))

    entities = sorted({r["entity"] for r in part["new"] + part["worsened"] if r.get("entity")})
    area = ", ".join(entities[:4]) + (" and others" if len(entities) > 4 else "")
    bits = [f"{counts['new']} new"] if counts["new"] else []
    if counts["worsened"]:
        bits.append(f"{counts['worsened']} worse")
    subject = f"Finance data checks: {' and '.join(bits)} issue{'s' if sum((counts['new'], counts['worsened'])) != 1 else ''}" \
              + (f" ({area})" if area else "") + f", build of {fmt_time(run['built_at'])}"

    txt = [f"Hi {name},", "",
           f"The finance data build of {fmt_time(run['built_at'])} found changes in the checks "
           f"for your area since the build of {fmt_time(run['previous_built_at'])}.", ""]
    html = [f"<p>Hi {escape(name)},</p>",
            f"<p>The finance data build of <b>{escape(fmt_time(run['built_at']))}</b> found changes in "
            f"the checks for your area since the build of {escape(fmt_time(run['previous_built_at']))}.</p>"]

    def detail(title, status, items):
        if not items:
            return
        txt.append(f"{title.upper()} ({len(items)})")
        html.append(f"<h3>{escape(title)} ({len(items)})</h3>")
        for test_id, rs in by_check(items):
            r0 = rs[0]
            head = f"{test_id} {r0.get('title') or ''} [{r0['severity']}]"
            txt.append(f"  {head}: {len(rs)} item{'s' if len(rs) != 1 else ''}")
            html.append(f"<p><b>{escape(head)}</b>: {len(rs)} item{'s' if len(rs) != 1 else ''}<br>")
            if r0.get("plain_english"):
                txt.append(f"    What it checks: {r0['plain_english']}")
                html.append(f"<i>What it checks:</i> {escape(r0['plain_english'])}<br>")
            if r0.get("if_it_fails"):
                txt.append(f"    What to do: {r0['if_it_fails']}")
                html.append(f"<i>What to do:</i> {escape(r0['if_it_fails'])}<br>")
            txt.append(f"    Who acts: {r0.get('action_owner') or 'not yet assigned'}")
            html.append(f"<i>Who acts:</i> {escape(r0.get('action_owner') or 'not yet assigned')}</p><ul>")
            shown = sorted(rs, key=lambda r: (r.get("entity") or "", r.get("period") or "", r["unit_key"]))
            for r in shown[:MAX_UNITS_PER_CHECK]:
                txt.append(f"    - {unit_line(r, status)}")
                html.append(f"<li>{escape(unit_line(r, status))}</li>")
            if len(rs) > MAX_UNITS_PER_CHECK:
                more = len(rs) - MAX_UNITS_PER_CHECK
                txt.append(f"    ...and {more} more in the attached list")
                html.append(f"<li><i>...and {more} more in the attached list</i></li>")
            html.append("</ul>")
        txt.append("")

    def tally(title, items):
        if not items:
            return
        c = collections.Counter(f"{r['test_id']} {r.get('title') or ''}" for r in items)
        txt.append(f"{title.upper()} ({len(items)})")
        html.append(f"<h3>{escape(title)} ({len(items)})</h3><ul>")
        for k, n in sorted(c.items()):
            txt.append(f"  {k}: {n}")
            html.append(f"<li>{escape(k)}: {n}</li>")
        txt.append("")
        html.append("</ul>")

    detail("New since the last build", "new", part["new"])
    detail("Worse than the last build", "worsened", part["worsened"])
    tally("Still open, High severity", high_open)
    tally("Fixed since the last build", part["resolved"])

    if report_url:
        txt.append(f"Full detail is in the ZM Finance reports in Power BI: {report_url}")
        html.append(f'<p>Full detail is in the <a href="{escape(report_url)}">ZM Finance reports</a> '
                    f'in Power BI.</p>')
    else:
        txt.append("Full detail is in the ZM Finance reports in Power BI.")
        html.append("<p>Full detail is in the ZM Finance reports in Power BI.</p>")
    txt.append("Every item above, with its full detail, is in the attached list.")
    html.append("<p>Every item above, with its full detail, is in the attached list.</p>")
    txt.append("You get this because the alert routing table lists you for these areas.")
    html.append("<p style='color:#666'>You get this because the alert routing table lists you for these areas.</p>")
    return subject, "\n".join(txt), "\n".join(html), counts, attachment(units)


ATTACH_FIELDS = ["alert_status", "test_id", "title", "severity", "block", "entity", "period",
                 "unit_key", "metric_value", "previous_metric_value", "fail_reason", "if_it_fails"]
ATTACH_ORDER = {"new": 0, "worsened": 1, "ongoing": 2, "resolved": 3}


def attachment(units):
    """CSV of every item the summary mentions: new, worse, High still open, fixed."""
    import io
    keep = [r for r in units if r["alert_status"] in ("new", "worsened", "resolved")
            or (r["alert_status"] == "ongoing" and r["severity"] == "High")]
    keep.sort(key=lambda r: (ATTACH_ORDER.get(r["alert_status"], 9), r["test_id"],
                             r.get("entity") or "", r.get("period") or "", r["unit_key"]))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=ATTACH_FIELDS, extrasaction="ignore", lineterminator="\r\n")
    w.writeheader()
    for r in keep:
        row = {k: r.get(k) for k in ATTACH_FIELDS}
        row["alert_status"] = {"ongoing": "still open", "resolved": "fixed",
                               "worsened": "worse"}.get(row["alert_status"], row["alert_status"])
        w.writerow(row)
    return buf.getvalue().encode("utf-8-sig")             # BOM so Excel opens it cleanly


def read_log(path, modes):
    """(run_id, recipient) pairs already done in one of these modes."""
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8", newline="") as f:
        return {(r["run_id"], r["recipient_email"]) for r in csv.DictReader(f) if r.get("mode") in modes}


def open_log(path):
    """Append handle on the log; a log with older columns is set aside first."""
    if os.path.exists(path):
        with open(path, encoding="utf-8", newline="") as f:
            header = next(csv.reader(f), [])
        if header != LOG_FIELDS:
            os.replace(path, path[:-4] + "_before_" + dt.datetime.now().strftime("%Y%m%d%H%M%S") + ".csv")
    new = not os.path.exists(path)
    f = open(path, "a", encoding="utf-8", newline="")
    w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
    if new:
        w.writeheader()
    return f, w


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=os.path.join("Scripts", "out", "dq_alerts"))
    ap.add_argument("--input-csv", help="read alerts from a saved CSV instead of the database")
    ap.add_argument("--report-url", default=os.environ.get("DQ_REPORT_URL", REPORT_URL),
                    help="link to the Power BI report (default: $DQ_REPORT_URL)")
    mode_arg = ap.add_mutually_exclusive_group()
    mode_arg.add_argument("--send", action="store_true", help="send to the real recipients")
    mode_arg.add_argument("--test-to", metavar="ADDR", help="send every summary to ADDR only, no cc")
    args = ap.parse_args()
    mode = "sent" if args.send else "test" if args.test_to else "dry-run"
    smtp = smtp_settings() if mode != "dry-run" else None   # fail early, before any work

    rows = load_csv(args.input_csv) if args.input_csv else load_db()
    if not rows:
        print("dq_alerts is empty: no failures this build or last. Nothing to send.")
        return 0
    run = rows[0]
    if run["alert_status"] == "baseline":
        print(f"Build {run['run_id']} is the first one recorded, so there is nothing to compare "
              f"with yet. Nothing sent; the next build will be compared with this one.")
        return 0

    unrouted = [r for r in rows if r["triggers_alert"] and not r.get("recipient_email")]
    if unrouted:
        print(f"WARNING: {len(unrouted)} new or worse items match no one in dq_alert_routing:")
        for t, n in collections.Counter((r["test_id"], r.get("entity")) for r in unrouted).items():
            print(f"  {t[0]} {t[1]}: {n}")

    people = collections.defaultdict(list)
    for r in rows:
        if r.get("recipient_email"):
            people[r["recipient_email"]].append(r)

    os.makedirs(args.out, exist_ok=True)
    log_path = os.path.join(args.out, "alert_log.csv")
    already = read_log(log_path, {mode})
    stamp = dt.datetime.now().isoformat(timespec="seconds")
    server = smtp_connect(smtp) if smtp else None
    sender = smtp["sender"] if smtp else DRY_RUN_SENDER
    logf, log = open_log(log_path)
    done = skipped_placeholder = failed = 0
    try:
        for email, rs in sorted(people.items()):
            if not any(r["triggers_alert"] for r in rs):
                continue                                   # nothing new or worse for them
            if (str(run["run_id"]), email) in already:
                print(f"  skip {email}: already {mode} for this build")
                continue
            if mode == "sent" and is_placeholder(email):
                print(f"  skip {email}: still a placeholder in dq_alert_routing")
                skipped_placeholder += 1
                continue
            name = rs[0]["recipient_name"]
            cc = sorted({a for r in rs for a in split_addrs(r.get("cc_email"))} - {email})
            if mode == "sent":
                cc = [a for a in cc if not is_placeholder(a)]
            subject, text, html, counts, csv_bytes = render(name, rs, run, args.report_url)
            msg = EmailMessage()
            msg["From"], msg["Subject"] = sender, subject
            if mode == "test":
                msg["To"], msg["Subject"] = args.test_to, f"[TEST for {email}] {subject}"
            else:
                msg["To"] = f"{name} <{email}>"
                if cc:
                    msg["Cc"] = ", ".join(cc)
            msg.set_content(text)
            msg.add_alternative(f"<html><body style='font-family:Segoe UI,Arial,sans-serif'>{html}</body></html>",
                                subtype="html")
            built = fmt_time(run["built_at"]).replace(" ", "_").replace(":", "")
            msg.add_attachment(csv_bytes, maintype="text", subtype="csv",
                               filename=f"finance_data_checks_{built}.csv")
            fname = re.sub(r"[^a-z0-9]+", "_", email.lower()).strip("_") + f"_{str(run['run_id'])[:8]}.eml"
            with open(os.path.join(args.out, fname), "wb") as f:
                f.write(bytes(msg))
            error = ""
            if server:
                try:
                    server.send_message(msg)
                except Exception as e:                     # log it, carry on with the others
                    error = f"{type(e).__name__}: {e}"
                    failed += 1
            entry = dict(logged_at=stamp, run_id=run["run_id"], built_at=run["built_at"],
                         recipient_email=email, recipient_name=name, cc="; ".join(cc),
                         mode=mode if not error else "failed", file=fname, error=error, **counts)
            log.writerow(entry)
            logf.flush()                                   # a crash part-way keeps what was sent
            if not error:
                done += 1
            print(f"  {email}{' cc ' + ', '.join(cc) if cc and mode != 'test' else ''}: "
                  f"{counts['new']} new, {counts['worsened']} worse, {counts['still_open_high']} High still open, "
                  f"{counts['resolved']} fixed -> {fname}{'  FAILED ' + error if error else ''}")
    finally:
        logf.close()
        if server:
            server.quit()

    what = {"dry-run": "written (dry run, nothing sent)", "test": f"sent to {args.test_to} only",
            "sent": "sent"}[mode]
    print(f"{done} summar{'y' if done == 1 else 'ies'} {what}. Files in {args.out}; log {log_path}")
    if skipped_placeholder:
        print(f"{skipped_placeholder} skipped: recipient still a placeholder in dq_alert_routing.")
    if failed:
        print(f"{failed} failed to send; see the log. Rerun to retry them (sent ones are not repeated).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
