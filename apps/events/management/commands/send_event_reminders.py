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
                f"Hi {registration.full_name},\n\nA reminder that {event.title} is tomorrow.\n\n"
                f"{event.when_and_where()}\n\nSee you there,\nDITA",
                to=registration.email,
            ):
                registration.reminded_at = timezone.now()
                registration.save(update_fields=["reminded_at"])
                sent += 1
        self.stdout.write(f"Sent {sent} event reminders.")
