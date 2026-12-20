from django.core.management.base import BaseCommand

from rent.accountability import open_cases, refresh


class Command(BaseCommand):
    help = "Refresh collection follow-up from existing bills without posting charges, payments or SMS."

    def handle(self, *args, **options):
        refresh()
        self.stdout.write(f"Open collection cases: {open_cases().count()}")
