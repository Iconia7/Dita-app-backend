from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.events.models import EventRegistration
from apps.website.mail import send_email


class Command(BaseCommand):
    help = "Emails everyone who saved a spot on the website for an event happening tomorrow. Run it once a day."

    def handle(self, *args, **options):
        tomorrow = timezone.localdate() + timedelta(days=1)
        waiting = EventRegistration.objects.filter(event__date__date=tomorrow, reminded_at=None).select_related("event")
        sent = 0
        for registration in waiting:
            event = registration.event
            if send_email(
                f"Tomorrow: {event.title}",
                to=registration.email,
                eyebrow="See you tomorrow",
                title=event.title,
                text=f"Hi {registration.full_name}, a reminder that you saved a spot at this event.",
                rows=event.when_and_where(),
                note="Check in with the DITA app when you arrive to earn 20 points.",
            ):
                registration.reminded_at = timezone.now()
                registration.save(update_fields=["reminded_at"])
                sent += 1
        self.stdout.write(f"Sent {sent} event reminders.")
