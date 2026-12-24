import logging

from django.conf import settings
from django.core.mail import EmailMessage

logger = logging.getLogger(__name__)


def send_email(subject, body, to, reply_to=None):
    """Send one plain email. Returns whether it was sent; a mail problem never breaks the request."""
    if not settings.EMAILS_ENABLED:
        return False
    try:
        # A line break in a subject is refused by Django, and people type anything into a form
        subject = " ".join(subject.split())
        EmailMessage(subject, body, to=[to], reply_to=[reply_to] if reply_to else None).send()
        return True
    except Exception:
        logger.exception("Could not send an email")
        return False
