# Smart Property Manager (SPM)

Django foundation for managing one landlord's portfolio of up to 10 properties and 10–30 units. Local development uses SQLite; production can use PostgreSQL. Currency: UGX. Bank workflow: Equity Bank Uganda statement import/reconciliation initially; direct API integration is a later bank-approved phase.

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
- Use synthetic data for acceptance testing. Confirm the final period, payment-day fee rule, post-exit treatment and caps with the client before live use. Run concurrency tests against PostgreSQL. Mobile money, automated SMS and direct bank connections remain separate work.

## Portal, approvals and daily use

Run the upgrade steps above before starting the updated web and Celery processes. Portal accounts start empty. No tenant receives a login automatically.

1. In Tenants, choose Register move-in. Select an available unit, check the suggested rent and review the dates, fees and opening payments before activation. For a returning tenant choose Existing tenant.
2. From a tenant statement, a manager can create one login specifically for that agreement. Confirm the recipient’s identity and share the temporary password privately. At first sign-in the resident must choose a new password. Suspend or restore access from the same statement. A closed agreement remains available for record keeping until access is suspended.
3. Tenants sign in at the normal login page. Their home is `/portal/`. Statements and verified receipts can be printed or saved as PDF from the print dialog. Agreement downloads require authentication. Keep the agreements storage directory private and outside web-server static aliases.
4. The bell opens in-app updates. The daily Celery assessment task also checks upcoming rent, grace deadlines and arrears. Managers use Requests & alerts for maintenance updates and payment review. No outbound SMS or email is sent.
5. Cashiers must have assigned properties. Use a separate manager account for approval. The cash recording user cannot approve their own receipt from Payments. This includes managers who record opening cash. Existing payment history is retained. Use statement corrections for financial errors.
6. Managers can edit properties, unit defaults and tenant contact details. Use a scheduled rent change for an existing lease. Delete only unused records after reviewing the confirmation page. Keep linked records and close tenancies through the statement.

### Mobile integration boundary

Leave RENT_PROVIDER and RENT_MERCHANT unset. No live MTN or Airtel adapter ships with this release. An approved integration must supply a trusted Python provider class with collect(attempt) and lookup(attempt). Use the attempt UUID for provider idempotency. The scheduled worker polls pending requests. Normalize the provider lookup to status, reference, merchant, currency, amount in Decimal, transaction_id and timezone-aware received_at. Only a matching confirmed SUCCESS posts funds. REVIEW requires investigation. No browser assertion can confirm a payment. Validate provider authentication, retries, settlement, expired attempts and refunds in a sandbox before enabling live collection.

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

The bank's official export format must still be obtained and mapped to these normalized fields. The importer is atomic, rejects conflicting duplicate references and accepts positive incoming amounts only. This repository does not yet contain a live mobile-money/card checkout. Direct bank, mobile-money or gateway integration requires an approved provider, merchant credentials, verified callbacks, idempotency and security review.

## 6. Production deployment checklist
- Set `DB_ENGINE=postgresql` and configure `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST` and `DB_PORT`.
- Use a supported Ubuntu LTS VPS, PostgreSQL and Redis on private network interfaces.
- Set `DEBUG=False`, a unique long `SECRET_KEY`, strict `ALLOWED_HOSTS`, HTTPS and `CSRF_TRUSTED_ORIGINS`.
- Use Nginx + Gunicorn; run Celery workers and Celery Beat as supervised services.
- Store secrets outside source control; never commit `.env` or bank credentials.
- Configure encrypted off-site backups and test restoration.
- Enable 2FA, least-privilege property assignments, audit logging and staff offboarding.
- Add SMS provider integration only after sender ID, consent, delivery and cost testing.
- Complete financial, privacy, security and user acceptance testing before real collections.

## 7. Known next engineering tasks
1. Add historical overlap review for imported agreements and test concurrency on PostgreSQL.
2. Extend property-level filtering to every new staff-facing endpoint and add automated permission tests.
3. Implement notification templates, SMS provider adapter, deduplication and delivery logs.
4. Map the official Equity Bank export to the normalized importer and add statement-import batch reports.
5. Add provider refunds and settlement tracking. Internal reversals do not send money.
6. Add double-entry accounting journal and controlled landlord remittance workflow.
7. Add approval thresholds, management fee invoicing/payment tracking and landlord statements.

This is a development starter, not a production-ready financial platform. Review and harden it before processing real money or personal data.

## Financial dashboard and exports

Install the dependencies in requirements.txt before starting Django. Open Financial reports at `/reports/`, choose a landlord, property and dates, then apply the filters. PDF and Excel export all matching rows of the selected report. All reports exports a workbook with every report available to the signed-in user. Managers see 13 reports. Assigned staff see eight operational reports. Tenant accounts only have their own portal and statement.

- The dashboard covers the current month through today in Kampala time. The rent collection percentage divides rent allocated to posted bills due this month by the principal on those bills. Payments collected earlier can contribute to the percentage.
- Receipts follow the actual payment date. Verified receipts split into rent, penalties and remaining credit. Pending, reversed and rejected transactions remain in payment history without increasing receipts. Reports use current allocation and verification status, so corrections can change earlier reports.
- Arrears, occupancy and deposit balances are current snapshots. Overdue days start after the grace deadline. The seven-day dashboard forecast is read-only and excludes forecast amounts from totals.
- The landlord statement subtracts expenses marked paid by incurred date from rent and fee allocations on period receipts. It excludes deposits and unallocated credit. It does not calculate actual remittances, management commissions or bank settlement. Reconcile these before making a payout.
