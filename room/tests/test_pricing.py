import unittest
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from room.pricing import daily_charge, hourly_charge

KATHMANDU = ZoneInfo("Asia/Kathmandu")


class HourlyChargeTests(unittest.TestCase):
    def test_within_grace_returns_zero(self):
        start = datetime(2026, 11, 26, 10, 0, tzinfo=KATHMANDU)
        end = start + timedelta(minutes=15)
        res = hourly_charge(Decimal("500"), start, end, min_hours=1, grace_minutes=15)
        self.assertEqual(res.units, 0)
        self.assertEqual(res.total_amount, Decimal("0.00"))

    def test_past_grace_charges_min_one_hour(self):
        start = datetime(2026, 11, 26, 10, 0, tzinfo=KATHMANDU)
        end = start + timedelta(minutes=20)
        res = hourly_charge(Decimal("500"), start, end, min_hours=1, grace_minutes=15)
        self.assertEqual(res.units, 1)
        self.assertEqual(res.total_amount, Decimal("500.00"))

    def test_one_hour_ten_min_within_grace_stays_one_hour(self):
        start = datetime(2026, 11, 26, 10, 0, tzinfo=KATHMANDU)
        end = start + timedelta(hours=1, minutes=10)
        res = hourly_charge(Decimal("500"), start, end, min_hours=1, grace_minutes=15)
        self.assertEqual(res.units, 1)
        self.assertEqual(res.total_amount, Decimal("500.00"))

    def test_one_hour_twenty_min_rounds_up_to_two_hours(self):
        start = datetime(2026, 11, 26, 10, 0, tzinfo=KATHMANDU)
        end = start + timedelta(hours=1, minutes=20)
        res = hourly_charge(Decimal("500"), start, end, min_hours=1, grace_minutes=15)
        self.assertEqual(res.units, 2)
        self.assertEqual(res.total_amount, Decimal("1000.00"))

    def test_capped_at_daily_rate(self):
        start = datetime(2026, 11, 26, 10, 0, tzinfo=KATHMANDU)
        end = start + timedelta(hours=8)
        res = hourly_charge(
            Decimal("500"), start, end, min_hours=1, grace_minutes=15, daily_cap=Decimal("2500")
        )
        self.assertEqual(res.units, 8)
        self.assertEqual(res.total_amount, Decimal("2500.00"))


class DailyChargeTests(unittest.TestCase):
    def test_same_day_is_minimum_one_night(self):
        start = datetime(2026, 11, 26, 9, 0, tzinfo=KATHMANDU)
        end = datetime(2026, 11, 26, 11, 30, tzinfo=KATHMANDU)
        res = daily_charge(
            Decimal("2000"), start, end, checkout_time=time(12, 0), late_grace_minutes=30, late_fee=Decimal("500")
        )
        self.assertEqual(res.units, 1)
        self.assertEqual(res.late_fee, Decimal("0.00"))
        self.assertEqual(res.total_amount, Decimal("2000.00"))

    def test_two_calendar_nights_on_time(self):
        start = datetime(2026, 11, 26, 14, 0, tzinfo=KATHMANDU)
        end = datetime(2026, 11, 28, 12, 20, tzinfo=KATHMANDU)
        res = daily_charge(
            Decimal("2000"), start, end, checkout_time=time(12, 0), late_grace_minutes=30, late_fee=Decimal("500")
        )
        self.assertEqual(res.units, 2)
        self.assertEqual(res.late_fee, Decimal("0.00"))
        self.assertEqual(res.total_amount, Decimal("4000.00"))

    def test_late_checkout_adds_fee(self):
        start = datetime(2026, 11, 26, 14, 0, tzinfo=KATHMANDU)
        end = datetime(2026, 11, 27, 13, 0, tzinfo=KATHMANDU)
        res = daily_charge(
            Decimal("2000"), start, end, checkout_time=time(12, 0), late_grace_minutes=30, late_fee=Decimal("500")
        )
        self.assertEqual(res.units, 1)
        self.assertEqual(res.late_fee, Decimal("500.00"))
        self.assertEqual(res.total_amount, Decimal("2500.00"))


if __name__ == "__main__":
    unittest.main()
