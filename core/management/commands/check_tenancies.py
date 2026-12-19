from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import Count

from tenants.models import Tenancy


class Command(BaseCommand):
    help = "Read-only check for duplicate active agreements before tenants 0004."

    def handle(self, *args, **options):
        if Tenancy._meta.db_table not in connection.introspection.table_names():
            self.stdout.write("No tenancy table yet.")
            return
        conflicts = (
            Tenancy.objects.filter(status="ACTIVE")
            .values("unit_id")
            .annotate(n=Count("pk"))
            .filter(n__gt=1)
        )
        for row in conflicts:
            self.stdout.write(
                f"Unit {row['unit_id']} has {row['n']} active agreements."
            )
        if conflicts:
            raise CommandError("Resolve duplicate active agreements before migration.")
        self.stdout.write("No duplicate active agreements.")
