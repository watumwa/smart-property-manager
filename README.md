# Smart Property Manager (SPM)

A Django-based property and rental operations application for managing properties, tenancies, rent, collections and landlord reporting. The original target is one landlord's portfolio of up to 10 properties and 10–30 units. Currency: UGX.

## Project overview

| Area | Capabilities |
| --- | --- |
| Property management | Properties, units, tenants, lease dates, move-in and exit controls |
| Rent management | Monthly billing, policy-based late fees, advance credit and tenancy statements |
| Collection and finance | Cash verification, bank statement import, deposit balances, expenses and landlord accounts |
| Daily operations | Staff property assignments, collection follow-up, utilities and maintenance requests |
| Resident portal | Account-specific access, statements, verified receipts and maintenance enquiries |
| Reporting | Portfolio dashboards, financial reports and PDF/Excel exports |

## Architecture and developer entry points

| Directory | Responsibility |
| --- | --- |
| [accounts](accounts/) | Authentication and role boundaries |
| [properties](properties/), [tenants](tenants/), [movein](movein/) | Property, tenancy and move-in workflows |
| [rent](rent/), [payments](payments/) | Billing, penalties, collections and allocations |
| [operations](operations/) | Operational requests, approvals and scheduled tasks |
| [templates](templates/) | Django-rendered interfaces |
| [deploy](deploy/) | Container hosting, migration and scheduler entry points |

The stack uses Django, SQLite for local development, PostgreSQL for hosted installations and Celery/Redis for background jobs. Bank statement import is the initial bank workflow; direct API integration remains a separate bank-approved phase.

## Quick links

- [Local setup](#2-local-setup-windows-powershell)
- [Upgrade and data safety](#upgrading-an-existing-installation)
- [Portal, approvals and daily use](#portal-approvals-and-daily-use)
- [Cash and bank collection](#4-cash-and-bank-collection)
- [Financial reports and exports](#financial-dashboard-and-exports)
- [Northflank deployment guide](deploy/NORTHFLANK.md)

For a new isolated local environment, use the commands in **Local setup**. For existing data, first follow **Upgrading an existing installation**. The operational guide below documents financial and deployment boundaries; do not bypass its backup, PostgreSQL, authorization and provider acceptance requirements.


## Included in this foundation
- Manager/staff profile model and Django authentication.
- One landlord linked to multiple properties; units and staff-property assignments.
- Tenant and tenancy records, with move-in date, monthly billing day, grace period, daily late fee, optional penalty cap and agreement upload.
- Anniversary-based monthly rent periods, including safe billing for move-ins on the 29th, 30th or 31st.
- Idempotent daily late-fee assessments with policy snapshots and audit records.
- Tenancy-specific payment references, normalized bank statement import, matching and manager verification.
- Cash collection with unique receipt numbers and manager verification.
- Rent-first allocation with partial payments, late-fee allocation and automatic use of verified advance credit.
- Management fee, utility bill, maintenance request, expense and audit-log models.
- Responsive starter pages for dashboard, properties, tenants, rent register and payment verification.
- Management command to generate monthly rent charges.

## Upgrading an existing installation

Stop scheduled jobs and back up the database first. Restore the backup to a test database and run these commands against that copy before rollout.

```bash
python manage.py check_tenancies
python manage.py migrate --plan
python manage.py migrate
python manage.py check
python manage.py test
python manage.py generate_rent --dry-run
```

Resolve duplicate active units before migrating. The two 0004 migrations change schema without posting payments, rent or penalties. Review balances and the dry run before restarting workers. A dry run of rent generation does not preview penalties. Use a superuser or an active MANAGER profile for portfolio management. Django staff status alone no longer grants manager access. Assign other staff to properties. Financial admin records are read-only for superusers.

### Operating guide

- Register a move-in with the actual date. Activation posts every started period since move-in, so only use this workflow for agreements without earlier paid history. Only managers can confirm earlier months. Cash awaits verification in Payments. Managers record deposits separately using unique receipt references.
- Advance rent falls due at the period start. Arrears rent falls due the day after the period ends. A different fixed billing day requires an agreed first amount through the day before next month's anchor. Ordinary month-end dates clamp and then return to the original day.
- Rent collection shows posted bills. Rent calendar also forecasts future periods before credit. Arrears lists open balances after grace. Open a tenant statement to print, reconcile deposits, waive unpaid daily fees, schedule a future rent rate, correct receipts or close the account.
- Legacy agreements keep their existing billing day and current-month scheduling. On the statement, a manager may confirm recovery from a month after the last bill if all missing months share the same confirmed terms. This authorizes scheduled posting. Keep automated jobs paused during review. For mixed historic rates, reconcile separately before enabling recovery.
- Rejection and reversal require a reason. Bank corrections release the transaction for matching. Reversals retain retired allocations and replay verified payments by receipt time. They do not issue external refunds. A waived fee still counts toward its period cap.
- Exit requires a settled deposit and no pending receipts or future periods. The full final rent remains due. Fees stop after exit. Record subsequent arrears payments against the ended lease. Review any remaining credit separately.
- Use synthetic data for acceptance testing. Confirm the final period, payment-day fee rule, post-exit treatment and caps with the client before live use. Run concurrency tests against PostgreSQL. Direct bank connections remain separate work.

## Portal, approvals and daily use

Run the upgrade steps above before starting the updated web and Celery processes. Portal accounts start empty. No tenant receives a login automatically.

1. In Tenants, choose Register move-in. Select an available unit, check the suggested rent and review the dates, fees and opening payments before activation. For a returning tenant choose Existing tenant.
2. From a tenant statement, a manager can create one login specifically for that agreement. Confirm the recipient’s identity and share the temporary password privately. At first sign-in the resident must choose a new password. Suspend or restore access from the same statement. A closed agreement remains available for record keeping until access is suspended.
3. Tenants sign in at the normal login page. Their home is `/portal/`. Statements and verified receipts can be printed or saved as PDF from the print dialog. Agreement downloads require authentication. Keep the agreements storage directory private and outside web-server static aliases.
4. The bell opens in-app updates. The daily Celery assessment task also checks upcoming rent, grace deadlines and arrears. Managers use Requests & alerts for maintenance updates and payment review. SMS is optional and disabled by default.
5. Cashiers must have assigned properties. Use a separate manager account for approval. The cash recording user cannot approve their own receipt from Payments. This includes managers who record opening cash. Existing payment history is retained. Use statement corrections for financial errors.
6. Managers can edit properties, unit defaults and tenant contact details. Use a scheduled rent change for an existing lease. Delete only unused records after reviewing the confirmation page. Keep linked records and close tenancies through the statement.

### Property operations

Back up the database and run `python manage.py migrate` before starting the updated app. Open **Property operations** in the staff menu. Staff see assigned properties. Managers can access all properties.

- **Expenses** — Staff submit costs. A different manager must approve after submission or editing. For manager submissions, use a second manager account. Record the receipt after payment. Only paid expenses enter landlord statements by incurred date. Recording payment transfers no funds.
- **Utilities** — Managers enter service dates, meter or account, amount, payer and deadline. Use one bill per account, unit, agreement, utility type and month. Tenant bills require an agreement covering the service date. They appear on that agreement’s portal, separately from rent and late fees. Record tenant or manager settlements with a receipt. Submit landlord bills to Expenses once. Paying the linked expense closes the bill.
- **Maintenance** — Staff and tenants can report faults. Managers edit the assignment, estimate and final cost. Move to In progress, enter the actual cost (zero for free work), then complete. Submit the completed repair as an expense if applicable. Linked expenses use the submission date as the incurred date. Rejected linked expenses can be resubmitted. Cancel incorrect open requests and bills to preserve history.

### Landlord accounts

After backing up and running `python manage.py migrate`, managers can open **Landlord accounts**. The migration creates empty tables. It does not activate commissions or pay anyone.

1. Reconcile receipts, prior payouts, existing fees, advance credit and expenses first. Choose a property and the first unsettled month. Enter the signed opening balance in whole UGX, positive for money owed to the landlord and negative for amounts owed to management. Include adjustments for any previously settled activity in the opening month. Payment dates before this month stay outside the calculation, including later allocations of those older receipts. Reconcile those separately.
2. Enter the agreed commission percentage, agreement reference and payment methods received directly by the landlord. The two bank methods are preselected for the documented bank workflow. Review every method. One method must have the same recipient throughout the property and month. If receipts are split between accounts, reconcile externally before using payouts. Save only confirmed terms. Changes apply from a future month after the last scheduled rate. Existing non-waived legacy management fees cannot overlap the new system.
3. Each month uses current allocations on verified receipts by payment date. Commission applies to rent principal only, rounded half up to one shilling per property per month. Net due equals rent plus collected penalties less direct receipts, commission and paid expenses by incurred date. This assumes management funded those expenses. Deposits and unapplied credits are excluded. Corrections can change earlier months and negative balances carry forward.
4. Request a full or partial payout. One request at a time reserves funds per property. A different manager reviews it from Requests & alerts. Rejection or cancellation requires a reason and releases funds. Only cancel an approved request after checking that payment has not been sent.
5. Confirm beneficiary and funds independently. Make the transfer outside this application. Record the unique transaction reference once. References ignore case. Paid records are final. A reversal or expense can block recording if the balance has fallen. In that case reconcile the actual transfer before any further action. The application does not initiate transfers, automatically settle commissions, or reconcile bank debits.
6. In **Financial reports**, Landlord balances shows all configured accounts as of today. Management commissions includes full activity months intersecting the date range. Landlord payouts lists completed entries by recording date. Filter by property or landlord and export to PDF or Excel. Run the approval workflow on PostgreSQL before production use.

### Optional collections and reminders

Keep provider variables empty during local testing. Configure secrets outside version control for both Django and Celery. Use Redis, a running Celery worker and one Beat scheduler. Restart all three application processes after configuration changes. Run `python manage.py test operations` for simulated provider checks.

**Flutterwave Uganda** — Configure `RENT_PROVIDER=payments.flutterwave.Flutterwave`, `RENT_MERCHANT` with the numeric account_id in verification results, and `FLW_SECRET_KEY` with a test secret first. Confirm Uganda collections are enabled. The portal uses the registered Uganda phone and tenant email for MTN or Airtel. The worker verifies by unique reference every minute. Only a verified match posts credit. A timeout keeps the request pending. Never repeat a prompt while verification is outstanding. Mismatches and requests unresolved after 24 hours go to Requests & alerts. Check the provider ledger before using Recheck with provider. Unresolved cases remain blocked pending investigation. Test authorization, declines, timeouts, duplicate verification, fees and settlement in the provider sandbox before using live keys. Refunds require separate handling.

**Twilio SMS** — Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, an approved `TWILIO_FROM` and `SMS_ENABLED=1` only after testing with authorized numbers. Each active tenant opts in or out under My rental. The 00:15 rent task queues at most one generic SMS per agreement per reminder day (seven and three days before rent, due day, grace deadline, first overdue day and weekly thereafter). Dispatch runs every 15 minutes from 08:00 to 18:45 local time. Consent, phone, active status and reminder eligibility are checked again. Superusers can inspect Reminder SMS records in admin. ACCEPTED means submitted. Delivery updates are polled for two subsequent calendar days. UNKNOWN is never automatically resent. Check provider logs before follow-up.


## 1. Requirements
- Python 3.11 or newer
- SQLite (included with Python) for local development
- PostgreSQL 14 or newer for production
- Redis (for the Celery worker and daily billing/penalty scheduler)

## 2. Local setup (Windows PowerShell)
```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```
Edit `.env` with a strong secret key. The default `DB_ENGINE=sqlite` creates the local `db.sqlite3` file automatically. Then run:
```powershell
python manage.py check_tenancies
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```
Open http://127.0.0.1:8000/ and sign in. Create the landlord first in `/admin/`, then add properties and vacant units. Use Tenants → Register move-in, or Existing tenant for a returning tenant.

## 3. Rent billing and daily penalties

When a tenancy is created, enter its move-in date and leave the monthly billing day blank to use the move-in day. A 31 January anchor safely bills on 28/29 February and returns to the 31st when the month supports it.

Each rent charge stores a snapshot of the grace period, daily late fee and optional cap. Later changes to a tenancy therefore apply only to future charges. A three-day grace period on rent due 12 February allows payment through 15 February; the first daily penalty is assessed on 16 February.

The following commands are idempotent and safe to rerun:

```powershell
python manage.py generate_rent
python manage.py assess_penalties
```

For automatic operation, run the Celery worker and Celery Beat with Redis available:

```powershell
celery -A config worker -l info
celery -A config beat -l info
```

The scheduler checks for a current-month charge daily at 00:05 and assesses late fees at 00:15 in `TIME_ZONE`. Database uniqueness prevents the same tenancy/month charge or the same charge/day penalty from being posted twice.

## 4. Cash and bank collection

Staff can record cash from the Payments screen. The system creates a unique `CASH-00000001` receipt number and leaves the payment pending until a manager verifies it. Cash records retain the cashier, payer, received time and notes. A final printable receipt is available after verification.

Each tenancy receives a stable payment reference such as `SPM-000123`. The tenant must include this code when paying the landlord's bank account.

Managers use the Payments screen to upload a normalized incoming-transactions CSV. An exact tenancy reference in the narrative creates a pending match automatically. Transactions without one remain in the unmatched queue until a manager identifies the correct active tenancy. A payment cannot be verified without its matched bank transaction, and allocation is restricted to rent charges belonging to that tenancy.

After verification, the system allocates the payment to the tenancy's oldest rent principal first and then to active late fees. Partial payments remain partially allocated. Excess money remains visible as unallocated tenant credit and is automatically applied when a later monthly charge is generated. The provider transaction time or cash-received time is used when reconciling penalties, rather than the later manager-verification time.

**Important:** do not use a tenant screenshot as proof of payment. The imported official bank record is the evidence used by this workflow.

## 5. Equity Bank statement format
The upload currently accepts a UTF-8 CSV with these normalized headers:

```csv
reference,transaction_date,amount,narrative
EQ-00001,2026-12-18T09:30:00+03:00,300000,Rent SPM-000123
```

The bank's official export format must still be obtained and mapped to these normalized fields. The importer is atomic, rejects conflicting duplicate references and accepts positive incoming amounts only. Provider settlement and direct bank sync still require separate reconciliation.

## 6. Production deployment checklist
- Set `DB_ENGINE=postgresql` and configure `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST` and `DB_PORT`.
- Use a supported Ubuntu LTS VPS, PostgreSQL and Redis on private network interfaces.
- Set `DEBUG=False`, a unique long `SECRET_KEY`, strict `ALLOWED_HOSTS`, HTTPS and `CSRF_TRUSTED_ORIGINS`.
- Use Nginx + Gunicorn; run Celery workers and Celery Beat as supervised services.
- Store secrets outside source control; never commit `.env` or bank credentials.
- Configure encrypted off-site backups and test restoration.
- Enable 2FA, least-privilege property assignments, audit logging and staff offboarding.
- Enable SMS only after sender ID, consent, delivery and cost testing.
- Complete financial, privacy, security and user acceptance testing before real collections.

## 7. Known next engineering tasks
1. Add historical overlap review for imported agreements and test concurrency on PostgreSQL.
2. Extend property-level filtering to every new staff-facing endpoint and add automated permission tests.
3. Review SMS delivery rates, message costs and opt-outs before expanding to other notification types.
4. Map the official Equity Bank export to the normalized importer and add statement-import batch reports.
5. Add provider refunds and settlement tracking. Internal reversals do not send money.
6. Add a double-entry accounting journal and bank settlement reconciliation.
7. Add approval thresholds and standalone management fee invoicing for commissions owed by owners.

This is a development starter, not a production-ready financial platform. Review and harden it before processing real money or personal data.

## Financial dashboard and exports

Install the dependencies in requirements.txt before starting Django. Open Financial reports at `/reports/`, choose a landlord, property and dates, then apply the filters. PDF and Excel export all matching rows of the selected report. All reports exports a workbook with every report available to the signed-in user. Managers see 16 reports. Assigned staff see eight operational reports. Tenant accounts only have their own portal and statement.

- The dashboard covers the current month through today in Kampala time. The rent collection percentage divides rent allocated to posted bills due this month by the principal on those bills. Payments collected earlier can contribute to the percentage.
- Receipts follow the actual payment date. Verified receipts split into rent, penalties and remaining credit. Pending, reversed and rejected transactions remain in payment history without increasing receipts. Reports use current allocation and verification status, so corrections can change earlier reports.
- Arrears, occupancy and deposit balances are current snapshots. Overdue days start after the grace deadline. The seven-day dashboard forecast is read-only and excludes forecast amounts from totals.
- The landlord statement subtracts expenses marked paid by incurred date from rent and fee allocations on period receipts. It excludes deposits and unallocated credit. This period statement shows income before management commissions and owner payouts. Use Landlord balances for the current amount available.

### Collection follow-up

Apply the schema migration with `python manage.py migrate` before restarting the web and worker processes. Run `python manage.py refresh_collections` to populate the queue from existing bills without posting charges, changing allocations or sending SMS. The daily late-fee task refreshes the queue before sending reminders. Keep one Beat scheduler and a worker running.

- Open **Collection follow-up** at `/follow-up/`. One case opens per active bill with unpaid principal after its saved grace deadline, regardless of whether penalties are enabled. A single eligible property collector is assigned automatically. Managers assign ambiguous cases and review unassigned properties.
- Collectors record full or partial payments through the existing cash form. Pending payments do not reduce rent. Other outcomes require an explanation, with a future date for promises and return visits. A missing outcome remains visible after an alert is acknowledged. Unresolved balances escalate on the second day past grace. Due commitments return to the collector queue.
- Residents can report a missing payment on an open bill. Management sees the private declaration, checks receipts and records an investigation outcome. This does not post money, suspend fees or mark a collector as holding cash. Verified allocations drive the outstanding amount. The existing custody register tracks actual cash. A disputed bill remains visible until management reviews it.
- Tenant reminders use portal accounts and the existing consent-based SMS service. Residents without portal access should contact management directly. A cash exchange that nobody reports cannot be detected from rent balances alone.
