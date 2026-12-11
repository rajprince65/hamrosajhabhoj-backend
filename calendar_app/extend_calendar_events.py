from django.core.management.base import BaseCommand

from calendar_app.services import extend_open_ended_series


class Command(BaseCommand):
    """Run daily (cron / Celery beat) to keep open-ended recurring series
    ("repeats forever" — no end date, no occurrence count) materialized
    RECURRING_HORIZON days into the future. Series with an explicit end
    date or occurrence count are fully generated at creation time and
    don't need this."""

    help = "Extend open-ended recurring calendar series to the rolling horizon."

    def handle(self, *args, **options):
        extended = extend_open_ended_series()
        self.stdout.write(self.style.SUCCESS(f"Extended {extended} open-ended series."))