from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.academics.models import Exam, Resource, Task, TimetableUpload
from apps.community.models import CommunityPost
from apps.events.models import Announcement, Event
from apps.users.models import User


class AccessTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="amina")
        self.other = User.objects.create(username="brian")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.when = timezone.now() + timedelta(days=1)

    def test_tasks_work_the_way_the_app_calls_them(self):
        created = self.client.post("/api/tasks/", {"title": "Essay", "due_date": self.when}, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        url = f"/api/tasks/{created.data['id']}/"
        self.assertEqual([t["title"] for t in self.client.get("/api/tasks/").data], ["Essay"])
        updated = self.client.put(url, {"is_completed": True}, format="json")
        self.assertEqual(updated.status_code, 200, updated.data)
        self.assertTrue(Task.objects.get().is_completed)
        self.assertEqual(self.client.delete(url).status_code, 204)

    def test_tasks_are_private(self):
        task = Task.objects.create(user=self.other, title="Private", due_date=self.when)
        self.assertEqual(self.client.get(f"/api/tasks/?user_id={self.other.pk}").data, [])
        self.assertEqual(self.client.delete(f"/api/tasks/{task.pk}/?user_id={self.other.pk}").status_code, 404)
        self.assertEqual(APIClient().get(f"/api/tasks/?user_id={self.other.pk}").status_code, 401)

    def test_only_staff_publish(self):
        event = Event.objects.create(title="Talk", description="", date=self.when, venue="ICT")
        news = Announcement.objects.create(title="News", message="")
        Resource.objects.create(title="Notes", resource_type="PDF")
        for path in ("events", "announcements", "resources"):
            self.assertEqual(APIClient().get(f"/api/{path}/").status_code, 200)
            self.assertEqual(self.client.post(f"/api/{path}/", {"title": "x"}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(f"/api/events/{event.pk}/").status_code, 403)
        self.assertEqual(self.client.delete(f"/api/announcements/{news.pk}/").status_code, 403)
        self.user.is_staff = True
        self.assertEqual(self.client.delete(f"/api/events/{event.pk}/").status_code, 204)

    def test_students_still_rsvp_and_check_in_once(self):
        event = Event.objects.create(title="Talk", description="", date=self.when, venue="ICT")
        self.assertEqual(self.client.post(f"/api/events/{event.pk}/rsvp/").status_code, 200)
        self.assertEqual(self.client.post(f"/api/events/{event.pk}/check_in/").data["new_points"], 20)
        self.assertEqual(self.client.post(f"/api/events/{event.pk}/check_in/").status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.points, 20)
        self.assertEqual(self.user.attendance_percentage, 0)  # it hasn't happened yet
        Event.objects.update(date=timezone.now() - timedelta(days=1))
        self.assertEqual(self.user.attendance_percentage, 100)

    def test_attendance_of_a_nonsense_id(self):
        self.assertEqual(self.client.get("/api/events/?attended_by=abc").data, [])

    def test_posts_come_in_pages(self):
        for n in range(12):
            CommunityPost.objects.create(user=self.user, content=str(n))
        page = lambda query: [p["content"] for p in self.client.get(f"/api/community-posts/{query}").data]
        self.assertEqual(page("?page=1&limit=10"), [str(n) for n in range(11, 1, -1)])
        self.assertEqual(page("?page=2&limit=10"), ["1", "0"])
        self.assertEqual(page("?page=3&limit=10"), [])
        self.assertEqual(len(page("")), 12)


class TimetableUploadTests(TestCase):
    def upload(self):
        return self.client.post("/upload-timetable/", {"myfile": SimpleUploadedFile("exams.xlsx", b"x")})

    def setUp(self):
        Exam.objects.create(course_code="ACS401", date=timezone.now(), venue="ICT")

    def test_strangers_cannot_replace_the_timetable(self):
        self.assertEqual(self.upload().status_code, 302)
        self.assertEqual(Exam.objects.count(), 1)

    def test_a_file_without_exams_keeps_the_old_ones(self):
        self.client.force_login(User.objects.create(username="staff", is_staff=True))
        with mock.patch("apps.academics.views.process_exam_excel", return_value=[]):
            self.assertEqual(self.upload().status_code, 200)
        self.assertEqual(Exam.objects.count(), 1)

    def test_a_good_file_replaces_them(self):
        self.client.force_login(User.objects.create(username="staff", is_staff=True))
        exam = {
            "course_code": "MAT212",
            "title": "Maths",
            "date": timezone.now(),
            "end_time": None,
            "venue": "LT1",
            "duration_hours": 2,
        }
        with mock.patch("apps.academics.views.process_exam_excel", return_value=[exam]):
            page = self.upload().content.decode()
        self.assertEqual([e.course_code for e in Exam.objects.all()], ["MAT212"])
        saved = TimetableUpload.objects.first()
        self.assertEqual((saved.file_name, saved.exam_count, saved.replaced_all), ("exams.xlsx", 1, True))
        self.assertIn("Timetable updated", page)
        self.assertIn("Last update:", page)

    def test_wrong_or_oversized_files_change_nothing(self):
        self.client.force_login(User.objects.create(username="staff", is_staff=True))
        page = self.client.post("/upload-timetable/", {"myfile": SimpleUploadedFile("a.pdf", b"x")}).content.decode()
        self.assertIn("Choose an Excel", page)
        with mock.patch("apps.academics.views.MAX_TIMETABLE_MB", 0):
            self.assertIn("larger than", self.upload().content.decode())
        self.assertIn("That file is damaged", self.upload().content.decode())
        self.assertEqual(Exam.objects.count(), 1)
        self.assertFalse(TimetableUpload.objects.exists())


class ExamPageTests(TestCase):
    def page(self, *days):
        for n, day in enumerate(days):
            Exam.objects.create(course_code=f"ACS40{n}A", date=timezone.now() + timedelta(days=day), venue="ICT")
        return self.client.get("/public/exams/?codes=ACS").content.decode()

    def test_countdown_to_the_first_paper(self):
        page = self.page(3, 9)
        self.assertIn("First paper in <strong>3 days", page)
        self.assertIn("ACS 400A", page)

    def test_countdown_to_the_next_paper(self):
        self.assertIn("Next paper <strong>tomorrow", self.page(-2, 1))

    def test_no_countdown_after_the_last_paper(self):
        self.assertNotIn(" paper <strong>", self.page(-2))

    def test_months_of_the_timetable(self):
        self.assertNotIn(" exams</p>", self.client.get("/public/exams/").content.decode())
        for month in (11, 12):
            Exam.objects.create(course_code="A1", date=datetime(2026, month, 9, tzinfo=dt_timezone.utc), venue="ICT")
        self.assertIn("November – December 2026 exams", self.client.get("/public/exams/").content.decode())
