from django.core.management.base import BaseCommand
from django.utils import timezone

from billing.models import Bill
from dues import services


class Command(BaseCommand):
    help = (
        "One-off: create ledger entries for bills that were settled with an unpaid balance "
        "BEFORE the dues app existed. Safe to re-run — bills that already have an entry are skipped."
    )

    def handle(self, *args, **options):
        bills = Bill.objects.filter(customer__isnull=False, due_amount__gt=0, due_entry__isnull=True)
        created = 0
        for bill in bills.iterator():
            if services.record_bill_due(bill, entry_date=timezone.localtime(bill.created_at).date()):
                created += 1
        self.stdout.write(self.style.SUCCESS(f"Created {created} customer due entr{'y' if created == 1 else 'ies'}."))