from django.core.management.base import BaseCommand

from rent.periods import recover


class Command(BaseCommand):
    help = "Recover missing periods since each approved start, or current month only for legacy leases."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        preview = options["dry_run"]
        rows = recover(preview=preview)
        for lease, month, due, amount in rows:
            self.stdout.write(
                f"Lease {lease} | {month:%Y-%m} | due {due} | UGX {amount}"
            )
        self.stdout.write(
            ("Preview" if preview else "Created") + f" {len(rows)} rent charge(s)."
        )
