import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)


def _as_text(content):
    """The same content for mail apps that show plain text."""
    rows = "\n".join(f"{label}: {value}" for label, value in content.get("rows", []))
    parts = [content["title"], content.get("text"), rows, content.get("quote"), content.get("note")]
    return "\n\n".join(part for part in parts if part) + "\n\nDITA\nhttps://dita.co.ke"


def send_email(subject, to, reply_to=None, **content):
    """
    Send one email in the DITA design. Returns whether it was sent; a mail problem never breaks the request.

    content: eyebrow, title, and optionally text, rows (label and value pairs), quote, note, and button (text and link).
    """
    if not settings.EMAILS_ENABLED:
        return False
    try:
        # A line break in a subject is refused by Django, and people type anything into a form
        subject = " ".join(subject.split())
        message = EmailMultiAlternatives(subject, _as_text(content), to=[to], reply_to=[reply_to] if reply_to else None)
        message.attach_alternative(render_to_string("website/email.html", content), "text/html")
        message.send()
        return True
    except Exception:
        logger.exception("Could not send an email")
        return False
