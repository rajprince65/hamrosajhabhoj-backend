from datetime import date, time, timedelta
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from attendance_system.attendance.models import AttendanceSession, DailyAttendanceFact
from attendance_system.attendance import services
from attendance_system.employees.models import Employee, WorkSchedule


class AttendanceMultiScheduleAndLateTests(APITestCase):
    def setUp(self):
        self.employee = Employee.objects.create(
            name="Aarav Sharma",
            department="Operations",
            role="Field Operator",
            joined_on=date(2025, 1, 1),
        )
        # Shift 1: Morning 09:00 - 13:00
        self.sched_morning = WorkSchedule.objects.create(
            employee=self.employee,
            shift_name="Morning Shift",
            is_default=True,
            shift_start=time(9, 0),
            shift_end=time(13, 0),
            hours_per_day=4,
        )
        # Shift 2: Afternoon 14:00 - 18:00
        self.sched_afternoon = WorkSchedule.objects.create(
            employee=self.employee,
            shift_name="Afternoon Shift",
            is_default=False,
            shift_start=time(14, 0),
            shift_end=time(18, 0),
            hours_per_day=4,
        )

    def test_multi_schedule_late_arrival_independent_tracking(self):
        """
        Employee checks in for morning shift late (09:40 AM > 09:00 + 15 min grace).
        Late arrival should be flagged as true.
        """
        today = timezone.localdate()
        fact = DailyAttendanceFact.objects.create(
            employee=self.employee,
            date=today,
            day_type=DailyAttendanceFact.DayType.WORKED,
        )
        # Check in at 09:40 AM
        check_in_dt = timezone.make_aware(timezone.datetime.combine(today, time(9, 40)))
        session = AttendanceSession.objects.create(
            daily_fact=fact,
            check_in=check_in_dt,
            check_out=check_in_dt + timedelta(hours=3),
        )

        self.assertTrue(services.is_late(fact))
        self.assertEqual(services.compute_log_status(fact), "late_arrival")

    def test_attendance_range_view_returns_all_sessions_and_late_status(self):
        """
        Verify that timeline/calendar endpoint returns all sessions and late status.
        """
        today = timezone.localdate()
        fact = DailyAttendanceFact.objects.create(
            employee=self.employee,
            date=today,
            day_type=DailyAttendanceFact.DayType.WORKED,
        )
        # Morning session: 09:30 AM (late)
        dt1_in = timezone.make_aware(timezone.datetime.combine(today, time(9, 30)))
        dt1_out = timezone.make_aware(timezone.datetime.combine(today, time(13, 0)))
        AttendanceSession.objects.create(daily_fact=fact, check_in=dt1_in, check_out=dt1_out)

        # Afternoon session: 14:00 (on time)
        dt2_in = timezone.make_aware(timezone.datetime.combine(today, time(14, 0)))
        dt2_out = timezone.make_aware(timezone.datetime.combine(today, time(18, 0)))
        AttendanceSession.objects.create(daily_fact=fact, check_in=dt2_in, check_out=dt2_out)

        url = reverse("attendance:employee-range", args=[self.employee.id])
        response = self.client.get(url, {"start": today.isoformat(), "end": today.isoformat()})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()
        self.assertEqual(len(data), 1)
        record = data[0]

        # Check every session is returned for the timeline
        self.assertEqual(len(record["sessions"]), 2)
        self.assertIn("checkInTime", record["sessions"][0])
        self.assertIn("checkOutTime", record["sessions"][0])
        # Status shows late
        self.assertEqual(record["status"], "late")

    def test_employee_attendance_log_table_shows_late_arrival(self):
        """
        Verify that the Attendance log table endpoint shows 'late_arrival' status.
        """
        today = timezone.localdate()
        fact = DailyAttendanceFact.objects.create(
            employee=self.employee,
            date=today,
            day_type=DailyAttendanceFact.DayType.WORKED,
        )
        # Check in at 09:35 AM (late for 09:00 shift)
        dt_in = timezone.make_aware(timezone.datetime.combine(today, time(9, 35)))
        dt_out = timezone.make_aware(timezone.datetime.combine(today, time(17, 0)))
        AttendanceSession.objects.create(daily_fact=fact, check_in=dt_in, check_out=dt_out)

        url = reverse("attendance:employee-log", args=[self.employee.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["status"], "late_arrival")
