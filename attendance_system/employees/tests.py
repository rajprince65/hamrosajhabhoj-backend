from datetime import date

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import Employee, WorkSchedule


class EmployeeModelTests(APITestCase):
    def test_initials_auto_derived_when_blank(self):
        emp = Employee.objects.create(name="Sita Rai")
        self.assertEqual(emp.initials, "SR")

    def test_single_word_name_uses_first_two_letters(self):
        emp = Employee.objects.create(name="Cher")
        self.assertEqual(emp.initials, "CH")

    def test_custom_initials_are_kept_as_given(self):
        emp = Employee.objects.create(name="Anonymous Contractor", initials="XX")
        self.assertEqual(emp.initials, "XX")


class EmployeeAPITests(APITestCase):
    def setUp(self):
        self.employee = Employee.objects.create(
            name="Sita Rai",
            department="Engineering",
            role="Backend Developer",
            joined_on=date(2024, 1, 15),
        )

    def test_list_employees_returns_formatted_joined_on(self):
        response = self.client.get(reverse("employee-list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["joinedOn"], "Jan 2024")

    def test_search_filters_across_name_role_department(self):
        Employee.objects.create(name="Hari Thapa", department="Sales", role="Rep")
        response = self.client.get(reverse("employee-list"), {"search": "engineering"})
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["name"], "Sita Rai")

    def test_department_filter_is_exact_match(self):
        Employee.objects.create(name="Hari Thapa", department="Sales", role="Rep")
        response = self.client.get(reverse("employee-list"), {"department": "Sales"})
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["name"], "Hari Thapa")

    def test_departments_action_returns_distinct_sorted_list(self):
        Employee.objects.create(name="Hari Thapa", department="Sales", role="Rep")
        Employee.objects.create(name="Another Eng", department="Engineering", role="QA")
        response = self.client.get(reverse("employee-departments"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, ["Engineering", "Sales"])

    def test_work_schedule_get_creates_sane_default(self):
        url = reverse("employee-work-schedule", args=[self.employee.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["shiftStart"], "09:00")
        self.assertEqual(WorkSchedule.objects.count(), 1)

    def test_work_schedule_get_is_idempotent(self):
        url = reverse("employee-work-schedule", args=[self.employee.id])
        self.client.get(url)
        self.client.get(url)
        self.assertEqual(WorkSchedule.objects.count(), 1)

    def test_work_schedule_patch_updates_fields(self):
        url = reverse("employee-work-schedule", args=[self.employee.id])
        self.client.get(url)  # ensure the default row exists first
        response = self.client.patch(
            url,
            {"shiftStart": "10:00", "weeklyOffDays": ["saturday"]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["shiftStart"], "10:00")
        self.assertEqual(response.data["weeklyOffDays"], ["saturday"])

    def test_work_schedule_rejects_invalid_weekday(self):
        url = reverse("employee-work-schedule", args=[self.employee.id])
        self.client.get(url)
        response = self.client.patch(url, {"weeklyOffDays": ["funday"]}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)