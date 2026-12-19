from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from properties.models import Landlord, Property, Unit
from tenants.models import Tenancy, Tenant

from .periods import recover


class ConcurrentBillingTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_workers_create_one_charge(self):
        site = Property.objects.create(
            name="Test", landlord=Landlord.objects.create(full_name="Test")
        )
        unit = Unit.objects.create(property=site, unit_number="A", monthly_rent=100)
        lease = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name="Test"),
            unit=unit,
            start_date=timezone.localdate(),
            monthly_rent=100,
        )
        ready = Barrier(2)

        def run(_):
            try:
                ready.wait(timeout=10)
                return len(recover())
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(run, range(2))), [0, 1])
        self.assertEqual(lease.rent_charges.count(), 1)
