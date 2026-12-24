from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.events.models import RSVP, Event, EventRegistration
from apps.users.models import User

from .models import ContactMessage, Leader, SiteSettings


class WebsiteTestCase(TestCase):
    def setUp(self):
        cache.clear()  # request limits are counted in the cache
        self.client = APIClient()
        self.now = timezone.now()

    def event(self, **kwargs):
        fields = {"title": "Flutter", "description": "", "date": self.now + timedelta(days=1), "venue": "ICT Lab"}
        return Event.objects.create(**{**fields, **kwargs})


class SiteTests(WebsiteTestCase):
    def test_empty_database_shows_no_invented_numbers_or_people(self):
        data = self.client.get("/api/site/").data
        self.assertEqual(data["stats"], {"active_members": 0, "app_students": 0, "events_held": 0})
        self.assertEqual(data["leaders"], [])
        self.assertEqual(data["contact"]["phone"], "")
        self.assertFalse(SiteSettings.objects.exists())

    def test_counts_and_leaders_are_live(self):
        for i, days in enumerate([5, -5, None]):
            User.objects.create_user(
                username=f"u{i}",
                password="x",
                admission_number=f"23-000{i}",
                membership_expiry=self.now + timedelta(days=days) if days else None,
            )
        self.event(date=self.now - timedelta(days=3))
        self.event()
        SiteSettings.objects.create(earlier_events_held=10)
        Leader.objects.create(name="Second", role="Secretary", order=2)
        Leader.objects.create(name="First", role="Chairperson", order=1)
        Leader.objects.create(name="Former", role="Chairperson", is_active=False)
        data = self.client.get("/api/site/").data
        self.assertEqual(data["stats"], {"active_members": 1, "app_students": 3, "events_held": 11})
        self.assertEqual([leader["name"] for leader in data["leaders"]], ["First", "Second"])


class ContactTests(WebsiteTestCase):
    message = {"name": "Jane W", "email": "jane@daystar.ac.ke", "topic": "partnership", "message": "Hello"}

    def test_message_is_saved_even_without_a_mail_server(self):
        with override_settings(EMAILS_ENABLED=False):
            response = self.client.post("/api/contact/", self.message, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(ContactMessage.objects.get().topic, "partnership")
        self.assertEqual(mail.outbox, [])

    @override_settings(EMAILS_ENABLED=True)
    def test_message_is_emailed_with_the_sender_as_reply_address(self):
        self.client.post("/api/contact/", {**self.message, "name": "Jane\nBcc: x@y.z"}, format="json")
        self.assertEqual(mail.outbox[0].reply_to, ["jane@daystar.ac.ke"])
        self.assertNotIn("\n", mail.outbox[0].subject)

    @override_settings(EMAILS_ENABLED=True)
    def test_typed_html_is_shown_as_text_in_the_email(self):
        self.client.post("/api/contact/", {**self.message, "message": "<b>Hi</b>\nthere"}, format="json")
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn("&lt;b&gt;Hi&lt;/b&gt;<br>there", html)
        self.assertIn("<b>Hi</b>\nthere", mail.outbox[0].body)

    @override_settings(EMAILS_ENABLED=True)
    def test_mail_problem_does_not_lose_the_message(self):
        with mock.patch("apps.website.mail.EmailMultiAlternatives.send", side_effect=OSError), self.assertLogs(level="ERROR"):
            self.assertEqual(self.client.post("/api/contact/", self.message, format="json").status_code, 201)
        self.assertEqual(ContactMessage.objects.count(), 1)

    def test_bad_input_is_refused(self):
        for change in ({"email": "nope"}, {"message": ""}, {"topic": "spam"}, {"message": "x" * 4001}):
            response = self.client.post("/api/contact/", {**self.message, **change}, format="json")
            self.assertEqual(response.status_code, 400, change)


class EventRegistrationTests(WebsiteTestCase):
    person = {"full_name": "Jane W", "email": "Jane@daystar.ac.ke", "student_id": "231234", "phone": "0712345678"}

    def register(self, event, **change):
        return self.client.post(f"/api/events/{event.id}/register/", {**self.person, **change}, format="json")

    @override_settings(EMAILS_ENABLED=True)
    def test_spot_is_saved_once(self):
        event = self.event(category="workshop")
        self.assertEqual(self.register(event).data, {"already_registered": False, "email_sent": True})
        again = self.register(event, email="JANE@daystar.ac.ke")
        self.assertEqual((again.status_code, again.data["already_registered"]), (200, True))
        self.assertEqual(EventRegistration.objects.get().student_id, "23-1234")
        self.assertEqual(len(mail.outbox), 1)
        for part in (mail.outbox[0].body, mail.outbox[0].alternatives[0][0]):
            self.assertIn("ICT Lab", part)
        self.assertEqual(self.client.get("/api/events/").data[0]["category_label"], "Workshop")

    def test_someone_going_in_the_app_and_on_the_website_counts_once(self):
        event = self.event()
        user = User.objects.create_user(username="jane", password="x", admission_number="23-1234")
        RSVP.objects.create(user=user, event=event)
        self.register(event)
        self.register(event, email="b@daystar.ac.ke", student_id="22-0001")
        self.assertEqual(self.client.get("/api/events/").data[0]["going_count"], 2)

    def test_past_event_is_refused_and_running_event_is_not(self):
        self.assertEqual(self.register(self.event(date=self.now - timedelta(hours=1))).status_code, 400)
        running = self.event(date=self.now - timedelta(hours=1), end_date=self.now + timedelta(hours=1))
        self.assertEqual(self.register(running).status_code, 201)

    def test_missing_details_are_refused(self):
        self.assertEqual(self.register(self.event(), phone="").status_code, 400)

    @override_settings(EMAILS_ENABLED=True)
    def test_reminder_goes_out_once_the_day_before(self):
        self.register(self.event())
        self.register(self.event(date=self.now + timedelta(days=3)))
        mail.outbox.clear()
        for _ in range(2):
            call_command("send_event_reminders", stdout=StringIO())
        self.assertEqual([m.subject for m in mail.outbox], ["Tomorrow: Flutter"])


@mock.patch.dict("os.environ", {"INTERNAL_API_KEY": "secret"})
class VerifyVoterTests(WebsiteTestCase):
    def verify(self, number):
        return self.client.get("/api/verify-voter/", {"admission_number": number}, HTTP_X_INTERNAL_KEY="secret").data

    def test_says_whether_the_student_is_a_member_and_their_student_email(self):
        User.objects.create_user(username="a", password="x", admission_number="23-1", email="A@daystar.ac.ke",
                                 membership_expiry=self.now + timedelta(days=1))
        User.objects.create_user(username="b", password="x", admission_number="23-2", email="b@gmail.com")
        self.assertEqual((self.verify("23-1")["is_member"], self.verify("23-1")["email"]), (True, "a@daystar.ac.ke"))
        self.assertEqual((self.verify("23-2")["is_member"], self.verify("23-2")["email"]), (False, None))

    def test_deactivated_account_cannot_vote(self):
        User.objects.create_user(username="a", password="x", admission_number="23-1", is_active=False)
        self.assertFalse(self.verify("23-1")["is_user"])
