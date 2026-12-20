# Property inspections and security deposit clearance

## Deploy on Northflank

Build the release with its updated requirements, including Pillow. Back up PostgreSQL. Run the existing Django migration job with the new image and the same database secrets as rental-web.

```sh
python manage.py migrate --noinput
python manage.py showmigrations movein
```

Confirm both movein migrations are marked [X], including 0002_inspections. Release web, worker and Beat from the same build. Before the migration finishes, the inspections routes return HTTP 503. Existing agreements need no backfill. Photos are resized, converted to JPEG and stored in the database. Include them in backup capacity estimates and restrict database backup access.

## From handover to clearance

1. Record rent and security separately. Under Inspections select the agreement. Assigned staff or a manager can record the seven areas, observations and a photo per area. Scheduled move-ins support an inspection before occupation.
2. The tenant signs through their own portal. For offline signatures print the report and have a manager upload a photograph of the signed paper. A manager signs as the landlord or authorised representative. A correction archives the old report and requires fresh signatures.
3. The tenant, assigned staff or manager records notice and the planned date. The notice appears in the staff inbox. A manager can withdraw it before a move-out inspection is recorded. To correct an unsettled move-out report, archive it first.
4. Compare each item with its move-in condition. Enter only the agreed tenant share of missing or damaged items. Normal wear carries no charge. Older leases without a baseline show that explicitly. Review and sign the move-out report before settlement.
5. Pay the refund outside the application. The manager enters its unique payment reference and confirms settlement once. Deductions are posted by checklist order up to the deposit held. Resolve any excess separately. A zero refund needs no payment reference. Settlement cannot be revised through this screen.
6. On or after the notice date, resolve pending payments, check the statement and select End tenancy and issue certificate. The unit becomes vacant. Print the certificate or save as PDF. Rent debt, fees and unused rent credit remain separate. The certificate covers the property and deposit only.
