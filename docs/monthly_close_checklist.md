# Monthly close checklist

The steps to take one month (first use: **November 2026**) from Finance's files to
signed-off numbers in Power BI. Work top to bottom; each step says who does it,
how, and what "done" looks like. Tick the boxes in a copy for the month, or in the
pull request that loads it.

Roles: **Finance** (the client's finance team; Mercy Koech for now), **Data**
(whoever runs the warehouse), **Approver** (publishes packs in the intake app),
**Lead** (Karithi; signs the month off).

---

## 0. Before the files arrive

- [ ] **Carry-overs from last month are closed or knowingly carried.** For
  November, from October:
  - ZARIB *DIB Bank* (2.44m) unmapped, waiting on Finance (C-20).
  - Seven provisional mappings and ZATL VAT to be confirmed by Finance.
  - October elimination journals not received (C-11 runs to September only).
  - C&P and MENA have no debtor listing (C-31).
  - October earnings queries: ZHL 580k not itemised, Malawi Jan-Sep down 42.6m,
    C&P "ic fee" 2.16m, ZARIB commissions 21.6m above the TB, Rwanda lines with
    no department.
- [ ] **Ask Finance for everything the month needs, in one message** (section 1).
- [ ] **Data: the environment works.** On the phone hotspot (school and hotel
  Wi-Fi block the database port; late at night it can drop too, retry later),
  `git pull` on the working branch, `dbt debug --target finance_pg` passes, and
  the profile has `role: dbt_build`.

## 1. What Finance sends

| File | Feeds | Notes |
|---|---|---|
| `YTD <Month> <Year> Consolidated Accounts.xlsx` | the TB, via the intake app | The pack. The month's FX rates, tax and accruals are read from it too |
| `<Month><YY> Budget and LYTD Comparison.xlsx` | budget and last year (LYTD) | Budget and LYTD are loaded **to October only**; November needs this file |
| `Earnings Listing as at <Month> <Year>.xlsx` | `earnings_listing` | Whole year restated each month |
| `Trade and Other Receivables as at <Month> <Year>.xlsx` | `debtor_analysis` | Replaces only the month |
| The month's elimination journals | intake app, Elimination journals | **Still missing for October** |
| Closing rates dated the **last day** of the month | intake app, FX rates | The pack's Rates tab has been dated the 1st every month since August (check S4 / C-19) |

Raw files go in `C:\Zarinet`, never in the repo.

## 2. Load the trial balance (intake app)

- [ ] **Preparer uploads the pack** for the month. Done when: no hard check fails
  (H1-H9). A hard failure refuses the pack and is not saved anywhere, so note what
  it said.
- [ ] **Resolve the soft checks before publishing:**
  - S3 / new accounts: map each one in **Account map**, with the reason in the
    note. Blank codes (H7) are resolved on the **Codes** screen.
  - S2 / accounts dropped since last month: confirm with Finance that each one
    closed, was renamed or merged. A rename is mapped to the same statement line.
  - S9 / unheaded column: ask Finance what it holds.
  - S4 / rates not dated at month end: enter month-end rates in step 3.
- [ ] **Approver publishes** the pack.
- [ ] **No other upload of the month is left waiting.** A second upload that was
  validated but never published stays in the app as "validated" (October had
  one). Publish the right one and discard the other, so it is clear which pack
  the numbers came from.

## 3. Reference data for the month (intake app, Reference data)

Every one of these must have the new month, or check C-30 fails and the foreign
entities have no KES figures (October's first build missed them).

- [ ] **FX rates, tax rates and TB accruals in one step**, once the pack is
  published:
  ```powershell
  python Scripts/prepare_month_reference.py --period 2026-11 --pack "C:\Zarinet\YTD November 2026 Consolidated Accounts.xlsx"
  ```
  It writes `fx_rate-`, `tax_rate-` and `tb_accrual-2026-11.csv` to
  `C:\Zarinet\November_2026_reference_data\`: rates from the pack's Rates tab,
  tax for every entity the pack computes it for (its `*0.3` formulas), and the
  month's accrual movements for ZAAC, ZARIB and C&P from the published pack.
  Import each on its Reference data screen. Read its notes: rates not dated at
  month end, accruals that do not net to nil. (Proven on September and October:
  identical to what the app holds, except that it also finds Rwanda's September
  tax, which the app lacks but which changes nothing that month.)
- [ ] **Budget, and last year (LYTD)**, from the Budget and LYTD workbook. Add
  the new month's sheet to `MONTHS` in `Scripts/extract_budget.py` (e.g.
  `('Nov', '2026-11')`, the sheet's own name), then:
  ```powershell
  python Scripts/extract_budget.py --workbook "C:\Zarinet\<Month><YY> Budget and LYTD Comparison.xlsx" --prior-year C:\Zarinet\Budget_LYTD_<year> --write
  ```
  Done when its self-checks pass. Import `budget.csv` and `budget_subsidiary.csv`
  on the app's Budget screens; copy `prior_year.csv` and
  `prior_year_subsidiary.csv` into `seeds/reference/` (last year is a seed, not
  app data) and commit.
- [ ] **Elimination journals** for the month.

## 4. Earnings and debtors (files to seeds)

```powershell
python Scripts/extract_debtor_packs.py --period 2026-11 --pack "C:\Zarinet\...\Trade and Other Receivables as at November 2026.xlsx"
python Scripts/extract_earnings_listing.py --period 2026-11 --listing "C:\Zarinet\...\Earnings Listing as at November 2026.xlsx"
```

- [ ] **Dry run first** (no `--write`). Done when: every entity ties to its own
  sheet total (debtors) and to the `Revenue - Foreign currency` control sheet and
  monthly summaries (earnings). Rounding notes are fine; a failure is not. If
  Finance changed a layout, fix the loader rather than the numbers.
- [ ] **Then `--write`**, and note anything reported for Finance (restatements of
  earlier months, missing departments, unitemised amounts).

## 5. Build

- [ ] **Back up** what the build replaces:
  `python -I C:\Zarinet\tools\backup.py C:\Zarinet\backups\before_<month>_close core.% subsidiary.% consolidation.% 'data_quality.dq_%' ref.%`
- [ ] **Seed, debtors before earnings** (a full-refresh of the debtors seed drops
  the views that read it until its own build runs):
  ```powershell
  dbt seed --target finance_pg --select debtor_analysis earnings_listing prior_year prior_year_subsidiary --full-refresh
  dbt build --target finance_pg
  ```
- [ ] Done when: **0 errors**. Then `python Scripts/build_warnings.py`: every
  warning against the last time that test ran. "same" is a known item; **NEW or
  UP is looked at before anything else**.

## 6. Checks that must pass before sign-off

Read from `data_quality.dq_test_results` / the Data Quality page, for the new month.

| Must be clean | What it proves |
|---|---|
| C-05, C-27 | Every entity's TB foots, and our TB reproduces the client's pack after accruals |
| C-18, C-30 | FX rates and every reference dataset cover the month |
| C-20, C-22 | Every account with a balance is mapped; nothing unmapped hides in the translation difference. ZARIB DIB Bank only if still with Finance |
| C-25 | Every income-statement account reaches a Group P&L line |
| C-12 | Subsidiary budget rolls up to the group budget |
| C-21, C-33 | No overlapping mappings; every mapping change since the last send has been reviewed |

| Reviewed and explained, each item | What it compares |
|---|---|
| C-28 | Our statement totals against the client's SCI and SFP, per entity (77 a month). October: 72 of 77, the 5 known: DIB Bank, ZHL due to Nigeria presentation, MENA rounding |
| C-29 | Our TB categories against the client's KES consolidated TB |
| C-31 | Debtor listing against TB trade receivables |
| C-34 | Earnings listing against TB income |
| C-03, C-09, C-19 | The app's upload exceptions (dropped accounts, unheaded columns, rate dates) |
| C-11 | Elimination journals balance (needs the month's journals) |

And three totals, by hand, against Finance's own figures:

- [ ] **Group P&L** income, expenses and profit before tax, year to date, against
  the TOTAL YTD block of Finance's Budget and LYTD workbook. October: 3,391.7m /
  2,082.7m / 1,309.1m against 3,391.0m / 2,081.9m / 1,309.1m.
- [ ] **Budget and LYTD** totals against the same workbook.
- [ ] **Earnings and debtors** totals against the files (step 4 already proves it;
  confirm the reports show the same).

## 7. Queries to Finance

- [ ] Everything from steps 2-6 that only Finance can answer goes in **one
  message, in order of priority**, with the amounts. The full list of open
  issues, each with its cause and action, is the CSV attached to the DQ email:
  `python Scripts/send_dq_alerts.py` (a dry run; nothing is sent) writes it to
  `Scripts\out\dq_alerts\`. Filter it to the month and to what Finance can
  answer.

## 8. Publish

- [ ] **Power BI: refresh in Desktop, then publish** (the service refresh fails on
  credentials). Check the month shows on the Group P&L, subsidiary statements,
  debtors and earnings pages.
- [ ] **DQ alert email** (until the scheduled job is hosted): set the SMTP
  variables in your own terminal, then
  `python Scripts/send_dq_alerts.py --send`. Goes to Mercy Koech, Karithi on cc.
- [ ] **Commit** the seeds and any loader change; push. Done when `git status`
  shows nothing left over: what is live in the warehouse must also be in git, or
  the next rebuild from GitHub undoes it (October's earnings, debtors and alert
  routing were live for a week before they were committed).

## 9. Sign-off

- [ ] Message the Lead: the month is built; Group P&L income / expenses / PBT and
  how they compare with Finance's figures; C-28 ties *n* of 77 with the
  exceptions named; open queries with Finance.
- [ ] **The Lead signs off** (control C-26, the release gate). Only then are the
  numbers "ready".

---

### Useful extracts

| Need | Command |
|---|---|
| The month's TB with statement columns | `python -I C:\Zarinet\tools\tb_statement_workbook.py 2026-11 <out.xlsx>` |
| The current account mapping | `python -I C:\Zarinet\tools\mapping_workbook.py <out.xlsx>` |
| Prove the DQ checks still fire | `dbt compile --target finance_pg --select dq_test_evaluations` then `python Scripts/dq_fault_test.py` |
