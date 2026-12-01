#!/usr/bin/env python
"""send_dq_alerts.py — one data quality summary per person, after each build.

Reads data_quality.dq_alerts (built by dbt) and writes each recipient a short
summary of their area, in tables, with new issues kept apart from recurring
ones:

    New          fails now, did not fail last build
    Recurring    already failing at the last build (a gap that grew says so)
    Fixed        failed last build, passes now

Each issue is one row per entity and TB period, with its risk (the check's
severity) and recurrence (how many TB periods the same issue is open in):
what is wrong and why, and what to do, with the amount in KES. Highest risk
first, then largest, then latest TB period.
The why comes from dq_failure_context: the account behind a gap, the category
the client files it under, the unmapped accounts. The tables show the largest
issues; the rest are in the attached CSV ("read more").

A recipient gets a summary only when they have something new, or a gap that grew, so a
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
SEVERITY_ORDER = {"High": 0, "Medium": 1, "Low": 2}
LOG_FIELDS = ["logged_at", "run_id", "built_at", "recipient_email", "recipient_name", "cc",
              "new", "worsened", "recurring", "still_open_high", "resolved", "mode", "file", "error"]


# ---- the warehouse record of what was sent -----------------------------------
# data_quality.dq_alert_sent (created by the dbt run-log hook) holds one row per
# recipient per build whose alerts were really sent. dq_alerts and C-33 measure
# "new" against the last of those builds, so a manual build in between cannot
# swallow an alert, and the record lives in the warehouse, not in a CSV on one
# machine. alert_log.csv is still written as a local copy.

def sent_store():
    """A writable connection for recording sends, or None when there is no database
    (a --input-csv rehearsal) or the table does not exist yet."""
    pw = os.environ.get("PG_PASSWORD")
    if not pw:
        return None
    import psycopg2
    conn = psycopg2.connect(host=HOST, port=PORT, user=USER, password=pw, dbname=DB,
                            connect_timeout=15)
    with conn.cursor() as cur:
        cur.execute("select to_regclass('data_quality.dq_alert_sent')")
        if cur.fetchone()[0] is None:
            conn.close()
            return None
    return conn


def sent_already(conn, run_id):
    """Recipients already sent this build, per the warehouse."""
    with conn.cursor() as cur:
        cur.execute("select recipient_email from data_quality.dq_alert_sent "
                    "where run_id = %s and mode = 'sent'", (str(run_id),))
        return {r[0] for r in cur.fetchall()}


def record_sent(conn, run_id, email, counts):
    with conn.cursor() as cur:
        cur.execute("insert into data_quality.dq_alert_sent "
                    "(run_id, recipient_email, sent_at, mode, new_issues, recurring_issues, fixed_issues) "
                    "values (%s, %s, now(), 'sent', %s, %s, %s)",
                    (str(run_id), email, counts["new"], counts["recurring"], counts["resolved"]))
    conn.commit()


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
    try:
        server.login(s["user"], s["password"])
    except smtplib.SMTPAuthenticationError as e:
        server.quit()
        sys.exit(f"The mail server ({s['host']}) refused the sign-in for {s['user']}: {e.smtp_code} "
                 f"{e.smtp_error.decode(errors='replace')}.\n"
                 "Use a Zoho app-specific password (Zoho Accounts > Security > App Passwords), not the "
                 "normal one. If that also fails, try DQ_SMTP_HOST=smtp.zoho.com, or ask the Zoho admin "
                 "to allow SMTP access for this account. Nothing was sent.")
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


EAT = dt.timezone(dt.timedelta(hours=3), "EAT")   # builds are stamped in UTC; readers are in Nairobi
MAX_NEW_ROWS = 15
MAX_RECURRING_ROWS = 10
STATUS_LABEL = {"new": "new", "worsened": "recurring (gap grew)", "ongoing": "recurring", "resolved": "fixed"}


# ---- values ------------------------------------------------------------------

def num(x):
    if x in (None, ""):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def flag(x):
    return x is True or str(x).lower() in ("true", "t", "1")


def short(x, signed=True):
    """5239779 -> 5.24m; -55418196.7 -> -55.4m; 1270000000 -> 1.27bn."""
    v = num(x)
    if v is None:
        return ""
    a = abs(v)
    if a >= 1e9:
        s = f"{a / 1e9:.2f}bn"
    elif a >= 1e6:
        s = f"{a / 1e6:.3g}m" if a < 1e8 else f"{a / 1e6:.0f}m"
    elif a >= 1e3:
        s = f"{a / 1e3:.3g}k" if a < 1e5 else f"{a / 1e3:.0f}k"
    elif a >= 1:
        s = f"{a:,.0f}"
    else:
        s = f"{a:.2f}"
    return ("-" if v < 0 and signed else "") + s


def humanize(text):
    """Shorten every long amount in a check's own wording: 183111367 -> 183m.
    Only standalone numbers: a date (2026-09), an account code (B70280, I10121)
    or a code with a slash (6821/000) is left exactly as written."""
    return re.sub(r"(?<![\w/.-])-?\d{4,}(?:\.\d+)?(?![\w/-])", lambda m: short(m.group()), text or "")


def as_time(x):
    if isinstance(x, str):
        try:
            x = dt.datetime.fromisoformat(x)
        except ValueError:
            return None
    if not isinstance(x, dt.datetime):
        return None
    if x.tzinfo is None:
        x = x.replace(tzinfo=dt.timezone.utc)
    return x.astimezone(EAT)


def fmt_time(x):
    t = as_time(x)
    return t.strftime("%a %d %b %Y, %H:%M EAT") if t else "unknown"


def month(p):
    try:
        return dt.date(int(p[:4]), int(p[5:7]), 1).strftime("%b %Y")
    except (TypeError, ValueError):
        return p or ""


def month_span(periods):
    """['2026-01'..'2026-06'] -> 'Jan-Jun 2026'; gaps listed: 'Jan, Mar, Apr 2026'."""
    ps = sorted({p for p in periods if p})
    if not ps:
        return ""
    if len(ps) == 1:
        return month(ps[0])
    idx = [int(p[:4]) * 12 + int(p[5:7]) for p in ps]
    if idx == list(range(idx[0], idx[0] + len(idx))):
        a, b = month(ps[0]).split(), month(ps[-1]).split()
        return f"{a[0]}-{b[0]} {b[1]}" if a[1] == b[1] else f"{month(ps[0])}-{month(ps[-1])}"
    if len({p[:4] for p in ps}) == 1:
        return ", ".join(month(p).split()[0] for p in ps) + " " + ps[0][:4]
    return ", ".join(month(p) for p in ps)


# ---- what is wrong, why, what to do -------------------------------------------

def explain(r):
    """(issue, cause, action) in plain words, from the facts in dq_failure_context."""
    t = r["test_id"]
    amt = num(r.get("amount_kes"))
    acct = " ".join(x for x in (r.get("account_no"), r.get("account_description")) if x)
    todo = r.get("if_it_fails") or ""

    if t == "C-29":
        cat, partner = r.get("category") or "", r.get("partner_category")
        side = "higher" if (amt or 0) > 0 else "lower"
        issue = f"{cat}: ours is {short(abs(amt or 0))} KES {side} than the client's TB"
        if partner:
            # name our account only when it explains a real share of the gap
            if acct and not flag(r.get("account_exact")) and abs(num(r.get("account_kes")) or 0) < 0.1 * abs(amt or 0):
                acct = ""
            if acct and flag(r.get("account_exact")):
                cause = (f"{acct} ({short(r.get('account_kes'))}) is mapped to {r.get('account_line_label') or cat}; "
                         f"the client files the same amount under {partner}.")
            elif acct:
                cause = (f"The client files this amount under {partner}. Largest of our accounts in {cat}: "
                         f"{acct} ({short(r.get('account_kes'))}).")
            else:
                cause = f"The same amount sits in {partner} in the client's TB."
            n = int(num(r.get("partner_line_count")) or 0)
            target = acct.split()[0] if acct else f"the accounts behind it"
            if n == 0:
                action = (f"None of our statement lines rolls up to {partner}. Finance to decide: add one, "
                          f"or accept the client's classification.")
            elif n == 1:
                action = f"Re-map {target} to {r.get('partner_line_label')}, or confirm the client's classification."
            else:
                action = f"Re-map {target} to a line under {partner}, or confirm the client's classification."
        elif cat == "(unmapped)":
            cause = f"Accounts with a balance but no mapping: {r.get('unmapped_accounts') or 'see C-20'}."
            action = "Map them in the Account map screen."
        elif (amt or 0) > 0:
            client_has = "nothing" if "nothing in this category" in (r.get("fail_reason") or "") else "less"
            share = abs(num(r.get("account_kes")) or 0) / abs(amt) if amt else 0
            if acct and flag(r.get("account_exact")):
                cause = (f"{acct} ({short(r.get('account_kes'))}) is mapped to {r.get('account_line_label') or cat}, "
                         f"which is the whole gap; the client's TB has {client_has} in {cat}.")
            elif acct and share >= 0.1:
                cause = (f"The client's TB has {client_has} in {cat}. Largest of our accounts in it: "
                         f"{acct} ({short(r.get('account_kes'))}).")
            else:
                cause = f"The client's TB has {client_has} in {cat} than we do." if client_has == "less" else \
                        f"The client's TB has nothing in {cat}."
            action = "Find where the client files it and re-map to match, or confirm the classification with Finance."
        else:
            if int(num(r.get("category_line_count")) or 0) == 0:
                cause = f"None of our statement lines rolls up to {cat}."
                action = f"Finance to decide whether to add a line for {cat}, and which accounts belong in it."
            else:
                cause = f"The client has more in {cat} than we do, and no other category is off by the same amount."
                action = f"Find the client's accounts in {cat} and check how we map them."
        return issue, cause, action

    if t == "C-28":
        what = (r.get("fail_reason") or "").split(":")[0] or "A statement total does not tie"
        issue = f"{what}: difference {short(amt)} KES"
        if num(r.get("linked_unmapped_kes")) is not None:
            return (issue, f"It is the unmapped balance: {r.get('unmapped_accounts')} "
                           f"({short(r.get('unmapped_kes'))}) has no mapping.",
                    "Map it in the Account map screen; the total then ties.")
        return (issue, "Usually an account classified differently from the client: see this month's "
                       "TB category lines (C-29).", todo)

    if t == "C-22":
        return (f"{short(amt)} KES of unmapped balance is hidden in the translation difference",
                f"No mapping for: {r.get('unmapped_accounts') or 'see C-20'}.",
                "Map them in the Account map screen.")

    if t == "C-20":
        ccy = r.get("functional_ccy") or ""
        local = f"{short(r.get('account_local'))} {ccy}".strip()
        kes = f" ({short(r.get('account_kes'))} KES)" if ccy and ccy != "KES" else ""
        return (f"{acct} has a balance of {local}{kes} but no mapping",
                "Not in the account map, so it reaches no statement line.",
                "Map it in the Account map screen.")

    if t == "C-34":
        lines = humanize(r.get("earnings_top_lines") or "")
        m = re.search(r"Listing (-?[\d.]+) vs TB movement (-?[\d.]+) (\w+): month difference (-?[\d.]+), "
                      r"YTD difference (-?[\d.]+)", r.get("fail_reason") or "")
        if m:
            listing, tb, ccy, diff, ytd = m.groups()
            issue = (f"Earnings listing {short(listing)} vs TB income {short(tb)} {ccy}: gap {short(diff)}"
                     + (f" (year to date {short(ytd)})" if abs(num(ytd) or 0) >= 1 else ""))
        else:
            issue = humanize(r.get("fail_reason"))
        return (issue,
                f"Largest gaps by revenue line: {lines}." if lines else "",
                "Check these lines against the month's TB postings; raise any gap that is not timing with Finance.")

    m = re.match(r"Upload check ([HS]\d): (.*)", r.get("fail_reason") or "", re.S)
    if m:
        check, message = m.groups()
        # The app's message is already plain words, and its numbers are dates
        # and account codes ("2026-09", "B70280"): left exactly as written.
        return (" ".join(message.split()),
                f"Found by the intake app's upload check {check} when the pack was uploaded.",
                APP_CHECK_ACTION.get(check, todo))

    return humanize(r.get("fail_reason")), "", todo


# What to do when one of the tb_intake app's upload checks fails (their results
# reach the alerts through stg_app_check_results). Hard checks refuse the pack,
# so only the soft ones normally appear here.
APP_CHECK_ACTION = {
    "S2": "Confirm with Finance whether each account was closed, renamed or merged; "
          "a renamed account needs its new code mapped to the same statement line.",
    "S4": "Ask Finance to date the closing rates at the month end, or enter the "
          "month-end rates on the app's FX rates screen.",
    "S5": "Check the flagged rows are accounts, not subtotals; if they are subtotals, "
          "ask Finance to remove them and re-upload.",
    "S7": "Confirm the change of coding scheme with Finance and record it in the "
          "app's codebook before mapping the new codes.",
    "S8": "Check the pack's KES column was translated at this month's rates; if it "
          "was left on last month's, ask Finance to correct it.",
    "S9": "Ask Finance what the unheaded column holds; if it is a balance we should "
          "read, they should give it a heading and re-upload.",
}


# ---- grouping ------------------------------------------------------------------

def area_name(rows):
    routes = {(r.get("route_entity") or "*", r.get("route_block") or "*") for r in rows}
    if ("*", "*") in routes:
        return "Group overview, all entities"
    ents = sorted({e for e, b in routes if e != "*"})
    blocks = sorted({b.split(". ", 1)[-1] for e, b in routes if e == "*" and b != "*"})
    parts = ents + [f"{b} checks" for b in blocks]
    return ", ".join(parts) or "Your checks"


# Checks that raise one item per account: one row per entity in the email, with
# the accounts themselves listed in the attachment.
ENTITY_GROUPED = {"C-32", "C-25"}


def c32_parts(r):
    """(account, balance KES, mapped-to line) from a C-32 item."""
    acct = (r["unit_key"].split("|") + ["", "", ""])[2]
    bal = re.search(r"balance (-?[\d.]+) KES", r.get("fail_reason") or "")
    line = re.search(r"Mapped to (\S+?)(?: by|\.|$)", r.get("fail_reason") or "")
    return acct, num(bal.group(1)) if bal else None, line.group(1) if line else "?"


def group_amount(g):
    if g["key"][0] == "C-32":
        bals = [b for _, b, _ in map(c32_parts, g["rows"]) if b is not None]
        return max(bals, key=abs) if bals else None
    return num(g["head"].get("amount_kes"))


def explain_group(g):
    """(issue, cause, action) for a table row: one issue, or a per-entity bundle."""
    r, rows, t = g["head"], g["rows"], g["key"][0]
    if t == "C-32":
        parts = sorted(map(c32_parts, rows), key=lambda p: -abs(p[1] or 0))
        top = "; ".join(f"{a} ({short(b)}) to {ln}" for a, b, ln in parts[:2])
        n = len(rows)
        return (f"{n} new account{'s' if n != 1 else ''} to confirm",
                f"Each was mapped automatically when it first appeared. Largest: {top}.",
                "Confirm each mapping (all listed in the attachment) in the Account map screen.")
    if t == "C-25":
        eg = ", ".join(r_["unit_key"].split("|")[1] for r_ in rows[:3])
        n = len(rows)
        return (f"{n} income-statement account{'s' if n != 1 else ''} reach no Group P&L line",
                f"Their entity and statement line have no row in report_line_rule, so they are left "
                f"out of the Group P&L; e.g. {eg}.",
                r.get("if_it_fails") or "")
    return explain(r)


def issue_key(r):
    """The issue regardless of period: check + entity + what is affected."""
    issue = "(all)" if r["test_id"] in ENTITY_GROUPED else (r.get("issue_key") or r["unit_key"])
    return (r["test_id"], r.get("entity") or "", issue)


def period_desc(p):
    """Sort key putting the latest TB period first."""
    try:
        return -(int(p[:4]) * 12 + int(p[5:7]))
    except (TypeError, ValueError):
        return 0


def issue_groups(units, statuses):
    """One row per issue per TB period: highest risk first, then largest, then latest period."""
    g = collections.defaultdict(list)
    for r in units:
        if r["alert_status"] in statuses and not flag(r.get("is_secondary")):
            g[issue_key(r) + (r.get("period") or "",)].append(r)
    out = []
    for key, rs in g.items():
        rs.sort(key=lambda r: r["unit_key"])
        item = dict(key=key, issue=key[:3], period=key[3], rows=rs, head=rs[-1])
        item["amount"] = group_amount(item)
        out.append(item)
    out.sort(key=lambda x: (SEVERITY_ORDER.get(x["head"]["severity"], 0), -abs(x["amount"] or 0),
                            period_desc(x["period"]), x["key"]))
    return out


# ---- rendering -----------------------------------------------------------------

CSS_TABLE = "border-collapse:collapse;width:100%;font-size:13px;margin:6px 0 4px"
CSS_TH = "text-align:left;background:#1f2a44;color:#fff;padding:6px 8px;font-weight:600"
CSS_TD = "border-bottom:1px solid #e3e6ec;padding:6px 8px;vertical-align:top"
SEV_COLOUR = {"High": "#b42318", "Medium": "#b54708", "Low": "#475467"}


# Column widths: the issue and the action get the room.
COLUMNS = [("Entity", "8%"), ("TB period", "8%"), ("Risk", "7%"), ("Recurrence", "12%"),
           ("Issue and cause", "36%"), ("Action", "21%"), ("KES", "8%")]
RISK_LABEL = {"High": "High", "Medium": "Medium", "Low": "Low"}


def grew_note(r):
    return (f"Gap grew since the last build: was {short(r.get('previous_metric_value'))}, "
            f"now {short(r.get('metric_value'))}")


def link_causes(units):
    """One problem usually fails several checks for the same entity and TB period:
    an unmapped account (C-20) also leaves a balance in the translation plug (C-22),
    an '(unmapped)' TB category (C-29) and a statement total off by the same amount
    (C-28); a misclassified account moves a TB category (C-29) and the statement
    totals it feeds (C-28), and one gap often runs through several totals at once
    (total assets, equity and liabilities, profit). Count it once.

    Returns {(test_id, unit_key) of a knock-on failure: (test_id, unit_key) of the
    failure it is counted under}."""
    def tol(a):
        return max(100.0, 0.005 * abs(a))

    def amt(r):
        return num(r.get("metric_value")) or 0.0

    def key(r):
        return (r["test_id"], r["unit_key"])

    by_ep = collections.defaultdict(list)
    for r in units:
        if r["alert_status"] != "resolved" and not flag(r.get("is_secondary")):
            by_ep[(r.get("entity"), r.get("period"))].append(r)
    under = {}
    for rs in by_ep.values():
        c20 = sorted((r for r in rs if r["test_id"] == "C-20"), key=lambda r: -abs(num(r.get("amount_kes")) or 0))
        c29 = sorted((r for r in rs if r["test_id"] == "C-29"), key=lambda r: -abs(amt(r)))
        c28 = [r for r in rs if r["test_id"] == "C-28"]
        # an unmapped account: the plug, the '(unmapped)' category and a total the size of it
        if c20:
            for r in rs:
                if (r["test_id"] == "C-22"
                        or (r["test_id"] == "C-29" and r.get("category") == "(unmapped)")
                        or (r["test_id"] == "C-28" and num(r.get("linked_unmapped_kes")) is not None)):
                    under[key(r)] = key(c20[0])
        # statement totals off by the same amount are one gap; a TB category gap
        # of that size is its cause
        groups = []
        for r in (r for r in c28 if key(r) not in under):
            for g in groups:
                if abs(abs(amt(g[0])) - abs(amt(r))) <= tol(amt(g[0])):
                    g.append(r)
                    break
            else:
                groups.append([r])
        for g in groups:
            match = [x for x in c29 if key(x) not in under and abs(abs(amt(x)) - abs(amt(g[0]))) <= tol(amt(g[0]))]
            root = match[0] if match else g[0]
            for r in g:
                if r is not root:
                    under[key(r)] = key(root)
    return under


def also_label(r):
    """Short name of a knock-on failure for the 'Also shows in' line."""
    t = r["test_id"]
    if t == "C-28":
        what = (r.get("fail_reason") or "").split(" does not tie")[0] or "a statement total"
    elif t == "C-22":
        what = "translation difference"
    elif t == "C-29":
        what = f"TB category {r.get('category') or ''}".strip()
    else:
        what = r.get("title") or t
    return f"{t} {what} ({short(r.get('metric_value'))})"


def open_periods(units):
    """For each issue, the TB periods in which it is open now."""
    out = collections.defaultdict(set)
    for r in units:
        if r["alert_status"] in ("new", "worsened", "ongoing") and not flag(r.get("is_secondary")):
            out[issue_key(r)].add(r.get("period") or "")
    return out


def recurrence(g, periods):
    ps = sorted(periods.get(g["issue"], {g["period"]}) | {g["period"]})
    if len(ps) <= 1:
        return "This TB period only"
    return f"Open in {len(ps)} TB periods ({month_span(ps)})"


def table_html(groups, limit, periods):
    h = [f'<table style="{CSS_TABLE};table-layout:fixed">'
         + "".join(f'<col style="width:{w}">' for _, w in COLUMNS)
         + "<tr>" + "".join(f'<th style="{CSS_TH}{";text-align:right" if c == "KES" else ""}">{c}</th>'
                           for c, _ in COLUMNS) + "</tr>"]
    for g in groups[:limit]:
        r = g["head"]
        issue, cause, action = explain_group(g)
        sev = r.get("severity") or ""
        risk = (f'<span style="color:{SEV_COLOUR.get(sev, "#475467")};font-weight:700">'
                f'{escape(RISK_LABEL.get(sev, sev))}</span>')
        detail = (f'<span style="color:#667085;font-size:11px">{escape(r["test_id"])} '
                  f'{escape(r.get("title") or "")}</span><br><b>{escape(issue)}</b>')
        if r["alert_status"] == "worsened":
            detail += f'<br><span style="color:#b42318">{escape(grew_note(r))}</span>'
        if cause:
            detail += f'<br><span style="color:#475467">Cause: {escape(cause)}</span>'
        also = [x for row in g["rows"] for x in row.get("_also", [])]
        if also:
            detail += (f'<br><span style="color:#667085;font-size:12px">Also shows in: '
                       f'{escape("; ".join(also_label(x) for x in also))}</span>')
        h.append("<tr>" + "".join([
            f'<td style="{CSS_TD}"><b>{escape(r.get("entity") or "")}</b></td>',
            f'<td style="{CSS_TD}">{escape(month(g["period"]))}</td>',
            f'<td style="{CSS_TD}">{risk}</td>',
            f'<td style="{CSS_TD}">{escape(recurrence(g, periods))}</td>',
            f'<td style="{CSS_TD}">{detail}</td>',
            f'<td style="{CSS_TD}">{escape(action)}</td>',
            f'<td style="{CSS_TD};text-align:right">{escape(short(g["amount"]))}</td>',
        ]) + "</tr>")
    h.append("</table>")
    if len(groups) > limit:
        h.append(f'<p style="margin:2px 0 14px;font-size:13px"><b>Read more:</b> {len(groups) - limit} more '
                 f'in the attached list.</p>')
    return "\n".join(h)


def table_text(groups, limit, periods):
    out = []
    for g in groups[:limit]:
        r = g["head"]
        issue, cause, action = explain_group(g)
        out.append(f"- {r.get('entity')} | TB period {month(g['period'])} | {r.get('severity')} risk | "
                   f"{recurrence(g, periods)} | {r['test_id']} {r.get('title') or ''}")
        out.append(f"    Issue:  {issue}" + (f"  [KES {short(g['amount'])}]" if g["amount"] is not None else ""))
        if r["alert_status"] == "worsened":
            out.append(f"            {grew_note(r)}")
        if cause:
            out.append(f"    Cause:  {cause}")
        also = [x for row in g["rows"] for x in row.get("_also", [])]
        if also:
            out.append(f"    Also shows in: {'; '.join(also_label(x) for x in also)}")
        if action:
            out.append(f"    Action: {action}")
    if len(groups) > limit:
        out.append(f"  Read more: {len(groups) - limit} more in the attached list.")
    return out


def render(name, rows, run, report_url):
    """Subject, plain text, HTML, counts and the CSV attachment for one recipient."""
    seen, units = set(), []
    for r in rows:                         # one row per unit, even if two routes matched
        k = (r["test_id"], r["unit_key"])
        if k not in seen:
            seen.add(k)
            units.append(r)
    area = area_name(rows)

    # Count each problem once: a knock-on failure is folded into the failure that
    # causes it, and listed on that row as "Also shows in". The issue counts as
    # new if any part of it is new.
    under = link_causes(units)
    folded = collections.defaultdict(list)
    for u in units:
        k = (u["test_id"], u["unit_key"])
        if k in under:
            folded[under[k]].append(u)
    knock_on = [(u, under[(u["test_id"], u["unit_key"])]) for u in units if (u["test_id"], u["unit_key"]) in under]
    kept = []
    for u in units:
        k = (u["test_id"], u["unit_key"])
        if k in under:
            continue
        if k in folded:
            states = {u["alert_status"]} | {x["alert_status"] for x in folded[k]}
            status = "new" if "new" in states else "worsened" if "worsened" in states else u["alert_status"]
            u = dict(u, alert_status=status, _also=folded[k])
        kept.append(u)
    units = kept

    new = issue_groups(units, {"new"})
    # an issue whose gap grew is still recurring; its row says how much it grew
    recurring = issue_groups(units, {"ongoing", "worsened"})
    fixed = issue_groups(units, {"resolved"})
    periods = open_periods(units)

    # The group overview shows Medium and High in its tables; Low items (mostly
    # new accounts to confirm) are a count, and listed in full in the attachment.
    # An entity owner sees their own Low items, since confirming them is theirs.
    all_new, all_recurring = new, recurring
    low = []
    if area.startswith("Group overview"):
        low = [g for g in new + recurring if g["head"].get("severity") == "Low"]
        new = [g for g in new if g["head"].get("severity") != "Low"]
        recurring = [g for g in recurring if g["head"].get("severity") != "Low"]
    low_items = sum(len(g["rows"]) for g in low)
    low_note = ""
    if low:
        kinds = collections.Counter(g["head"].get("title") or g["key"][0] for g in low)
        what = "; ".join(f"{k} ({sum(len(g['rows']) for g in low if (g['head'].get('title') or g['key'][0]) == k)})"
                         for k in kinds)
        low_note = (f"Plus {low_items} low-risk item{'s' if low_items != 1 else ''} across "
                    f"{len({g['key'][1] for g in low})} entities, listed in the attachment: {what}.")

    high_open = sum(1 for g in new + recurring if g["head"].get("severity") == "High")
    counts = dict(new=len(new),
                  worsened=sum(1 for g in recurring if g["head"]["alert_status"] == "worsened"),
                  recurring=len(recurring),
                  still_open_high=high_open,
                  resolved=len(fixed))
    open_total = len(new) + len(recurring)
    data_to = month(max((u.get("period") or "" for u in units if u["alert_status"] != "resolved"), default=""))
    built = as_time(run["built_at"])
    day = built.strftime("%d %b") if built else ""

    subject = (f"Finance data checks: {area}, {day}: {counts['new']} new, {len(recurring)} recurring, "
               f"{high_open} high risk")

    # ---- HTML
    tiles = [("New", counts["new"], "#b42318"), ("Recurring", len(recurring), "#475467"),
             ("High risk", high_open, "#b42318"), ("Fixed", counts["resolved"], "#067647")]
    legend = ("New: first flagged in this build. Recurring: already open at the last build. High risk: open "
              "issues on checks rated High. Fixed: cleared since the last build. Recurrence: how many TB periods "
              "the same issue is open in. Each issue is counted once per entity and TB period.")
    tile_html = "".join(
        f'<td style="padding:8px 14px;border:1px solid #e3e6ec;text-align:center">'
        f'<div style="font-size:22px;font-weight:700;color:{c}">{n}</div>'
        f'<div style="font-size:12px;color:#475467">{label}</div></td>' for label, n, c in tiles)
    html = [
        f'<div style="font-family:Segoe UI,Arial,sans-serif;color:#101828;max-width:1100px">',
        f'<h2 style="margin:0 0 2px">Finance data checks: {escape(area)}</h2>',
        f'<div style="color:#475467;font-size:13px">Build of {escape(fmt_time(run["built_at"]))} · '
        f'TB periods up to {escape(data_to)} · compared with the build of '
        f'{escape(fmt_time(run["previous_built_at"]))}</div>',
        f'<p style="margin:12px 0 4px">Hi {escape(name)}, <b>{open_total} issues are open</b> in your area, '
        f'<b>{high_open} of them high risk</b>: {counts["new"]} new and {len(recurring)} recurring. '
        f'{counts["resolved"]} were fixed since the last build.</p>',
        f'<table style="border-collapse:collapse;margin:8px 0 4px"><tr>{tile_html}</tr></table>',
        f'<p style="font-size:12px;color:#667085;margin:4px 0 16px">{escape(legend)}</p>',
    ]
    if new:
        html.append('<h3 style="margin:16px 0 4px">New in this build</h3>')
        html.append(table_html(new, MAX_NEW_ROWS, periods))
    if recurring:
        html.append('<h3 style="margin:18px 0 4px">Recurring: still open from earlier builds</h3>')
        html.append(table_html(recurring, MAX_RECURRING_ROWS, periods))
    if low_note:
        html.append(f'<p style="font-size:13px;color:#475467;margin:10px 0">{escape(low_note)}</p>')
    if fixed:
        c = collections.Counter(f"{g['head']['test_id']} {g['head'].get('title') or ''}" for g in fixed)
        html.append('<h3 style="margin:18px 0 4px">Fixed since the last build</h3><p style="font-size:13px">'
                    + "; ".join(f"{escape(k)} ({n})" for k, n in sorted(c.items())) + "</p>")
    link = f'<a href="{escape(report_url)}">Open the ZM Finance reports in Power BI</a> · ' if report_url else ""
    html.append(f'<p style="font-size:13px;margin-top:18px">{link}Every issue, with full detail, is in the '
                f'attached list.</p>')
    html.append('<p style="font-size:12px;color:#667085">You get this because the alert routing table lists '
                'you for this area. Amounts are in KES unless stated.</p></div>')

    # ---- plain text
    txt = [f"Finance data checks: {area}",
           f"Build of {fmt_time(run['built_at'])}, TB periods up to {data_to}",
           "",
           f"Hi {name}, {open_total} issues are open in your area, {high_open} of them high risk: "
           f"{counts['new']} new and {len(recurring)} recurring. {counts['resolved']} were fixed "
           f"since the last build.", legend, ""]
    if new:
        txt += ["NEW IN THIS BUILD"] + table_text(new, MAX_NEW_ROWS, periods) + [""]
    if recurring:
        txt += ["RECURRING: STILL OPEN FROM EARLIER BUILDS"] + table_text(recurring, MAX_RECURRING_ROWS, periods) + [""]
    if low_note:
        txt += [low_note, ""]
    if fixed:
        txt += ["FIXED SINCE THE LAST BUILD"] + [f"  {g['head']['test_id']} {g['head'].get('entity')} "
                                                f"{month(g['period'])}" for g in fixed] + [""]
    if report_url:
        txt.append(f"Power BI: {report_url}")
    txt.append("Every issue, with full detail, is in the attached list.")

    return (subject, "\n".join(txt), "\n".join(html), counts,
            attachment(all_new, all_recurring, fixed, periods, knock_on))


ATTACH_FIELDS = ["status", "risk", "entity", "tb_period", "recurrence", "check", "check_title", "issue",
                 "cause", "action", "amount_kes", "previous_amount", "counted_under", "unit_key", "check_wording"]


def attachment(new, recurring, fixed, periods, knock_on=()):
    """CSV of every issue, one row per entity and TB period: new first, then
    recurring, then fixed; within each, highest risk, latest period, largest."""
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=ATTACH_FIELDS, lineterminator="\r\n")
    w.writeheader()
    for groups in (new, recurring, fixed):
        for g in groups:
            # a per-entity bundle (new accounts, orphan rows) is listed item by item
            items = [dict(g, rows=[x], head=x) for x in g["rows"]] if g["key"][0] in ENTITY_GROUPED else [g]
            for it in items:
                r = it["head"]
                if r["alert_status"] == "resolved":
                    issue, cause, action = humanize(r.get("fail_reason")), "", ""
                elif r["test_id"] in ENTITY_GROUPED:
                    issue, cause, action = humanize(r.get("fail_reason")), "", r.get("if_it_fails") or ""
                else:
                    issue, cause, action = explain(r)
                if r["alert_status"] == "worsened":
                    cause = (grew_note(r) + ". " + cause).strip()
                amount = c32_parts(r)[1] if r["test_id"] == "C-32" else r.get("amount_kes")
                w.writerow(dict(status=STATUS_LABEL.get(r["alert_status"], r["alert_status"]),
                                risk=r.get("severity"), entity=r.get("entity"),
                                tb_period=month(r.get("period")),
                                recurrence="" if r["alert_status"] == "resolved" else recurrence(g, periods),
                                check=r["test_id"], check_title=r.get("title"), issue=issue, cause=cause,
                                action=action, amount_kes=amount,
                                previous_amount=r.get("previous_metric_value") if r["alert_status"] == "worsened" else "",
                                counted_under="", unit_key=r["unit_key"], check_wording=r.get("fail_reason")))
    # the same problem showing in another check: listed, counted under its cause
    for r, (root_test, root_unit) in knock_on:
        w.writerow(dict(status="same issue as " + root_test, risk=r.get("severity"), entity=r.get("entity"),
                        tb_period=month(r.get("period")), recurrence="", check=r["test_id"],
                        check_title=r.get("title"), issue=humanize(r.get("fail_reason")), cause="", action="",
                        amount_kes=r.get("amount_kes"), previous_amount="",
                        counted_under=f"{root_test} {root_unit}", unit_key=r["unit_key"],
                        check_wording=r.get("fail_reason")))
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
        print(f"WARNING: {len(unrouted)} new or grown items match no one in dq_alert_routing:")
        for t, n in collections.Counter((r["test_id"], r.get("entity")) for r in unrouted).items():
            print(f"  {t[0]} {t[1]}: {n}")

    people = collections.defaultdict(list)
    for r in rows:
        if r.get("recipient_email"):
            people[r["recipient_email"]].append(r)

    os.makedirs(args.out, exist_ok=True)
    log_path = os.path.join(args.out, "alert_log.csv")
    # never send a real recipient the same build twice; tests and dry runs can repeat
    already = read_log(log_path, {mode}) if mode == "sent" else set()
    store = sent_store() if mode == "sent" and not args.input_csv else None
    if store is not None:                                  # the warehouse is the record that counts
        already |= {(str(run["run_id"]), e) for e in sent_already(store, run["run_id"])}
    stamp = dt.datetime.now().isoformat(timespec="seconds")
    server = smtp_connect(smtp) if smtp else None
    sender = smtp["sender"] if smtp else DRY_RUN_SENDER
    logf, log = open_log(log_path)
    done = skipped_placeholder = failed = 0
    try:
        for email, rs in sorted(people.items()):
            if not any(r["triggers_alert"] for r in rs):
                continue                                   # nothing new or grown for them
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
            msg["From"] = sender
            msg["Subject"] = f"[TEST for {email}] {subject}" if mode == "test" else subject
            if mode == "test":
                msg["To"] = args.test_to
            else:
                msg["To"] = f"{name} <{email}>"
                if cc:
                    msg["Cc"] = ", ".join(cc)
            msg.set_content(text)
            msg.add_alternative(f"<html><body style='font-family:Segoe UI,Arial,sans-serif'>{html}</body></html>",
                                subtype="html")
            built = (as_time(run["built_at"]) or dt.datetime.now()).strftime("%d_%b_%Y_%H%M")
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
                if store is not None:
                    record_sent(store, run["run_id"], email, counts)
            print(f"  {email}{' cc ' + ', '.join(cc) if cc and mode != 'test' else ''}: "
                  f"{counts['new']} new, {counts['worsened']} grown, {counts['still_open_high']} high risk open, "
                  f"{counts['resolved']} fixed -> {fname}{'  FAILED ' + error if error else ''}")
    finally:
        logf.close()
        if server:
            server.quit()
        if store is not None:
            store.close()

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
