from django.core.management.base import BaseCommand

from rent.services import assess_late_fees


class Command(BaseCommand):
    help = "Assess idempotent daily late fees for overdue rent charges."

    def handle(self, *args, **options):
        created = assess_late_fees()
        self.stdout.write(
            self.style.SUCCESS(f"Created {len(created)} late-fee assessment(s).")
        )
