from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import AppConfig, Semester


class SemesterAndStatusTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.today = timezone.localdate()

    def test_running_semester(self):
        Semester.objects.create(
            name="Semester 1", starts_on=self.today - timedelta(days=9), ends_on=self.today + timedelta(days=90)
        )
        semester = self.client.get("/api/semester/").data["semester"]
        self.assertEqual(semester["name"], "Semester 1")
        self.assertEqual(semester["starts_on"], (self.today - timedelta(days=9)).isoformat())

    def test_no_semester_between_terms(self):
        self.assertIsNone(self.client.get("/api/semester/").data["semester"])

    def test_semester_must_end_after_it_starts(self):
        with self.assertRaises(ValidationError):
            Semester(name="Bad", starts_on=self.today, ends_on=self.today).full_clean()

    def test_status_includes_expected_back(self):
        self.assertIsNone(self.client.get("/api/status/").data["expected_back"])
        AppConfig.objects.update(is_under_maintenance=True, expected_back=timezone.now())
        self.assertIsNotNone(self.client.get("/api/status/").data["expected_back"])
