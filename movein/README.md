# Move-in payments

## Northflank release

Use the new image for the migration job with the same database secrets as rental-web. Apply the migration before switching traffic. These tables are required by payment queries.

```sh
python manage.py migrate --noinput
python manage.py showmigrations movein
```

Confirm that 0001_initial is marked [X]. Deploy the same release to web, worker and Beat. The existing daily rent task activates scheduled agreements whose start date has arrived and whose unit is still vacant. If scheduling is unavailable, a manager can activate a due reservation from the statement. A conflicting occupancy or maintenance hold must be resolved first.

## Using the workflow

1. Open Tenants and register a move-in. Enter a confirmed date, rent, billing terms and required security deposit. A future date reserves the vacant unit in this wizard.
2. Enter the number of opening rental periods. The first period uses the agreed first amount when specified. Remaining periods use the monthly rent. This target does not create future debt or a late fee.
3. Record only actual rent cash in the cash field. Record a deposit separately with its receipt reference. A manager can record a separate additional fee receipt on the statement. Do not enter one combined payment as rent if it includes a deposit or fees.
4. Verify cash or match and verify a bank transfer. A configured mobile provider can confirm the outstanding rent or opening target. Until verification, payments do not fund rent coverage.
5. Check the statement for projected coverage. Existing rent bills are settled oldest first, then applicable penalties. Unused verified credit funds later bills as they are posted. Coverage changes with future rates. The preview covers up to 120 future periods.
6. For an early exit, reconcile pending payments and deposits first. Closing shortens the current period without automatically reducing the agreed rent. Cancel a future reservation from the manager actions on the statement.
7. Return any unused rent outside the application. Record each completed refund against its original verified receipt on the closed statement. Use a distinct reference per transaction. The system records evidence only. It does not send money or reduce physical cash awaiting handover.
