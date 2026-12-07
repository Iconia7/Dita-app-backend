import logging
import os

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

import firebase_admin
from firebase_admin import messaging

from apps.users.models import User

from .models import Announcement

logger = logging.getLogger(__name__)

_FCM_MULTICAST_LIMIT = 500


def _dispatch_announcement_push(announcement_id, title, message_body, image_url):
    """Send FCM multicast push notifications in batches of <= 500 tokens without crashing callers."""
    try:
        if not firebase_admin._apps:
            logger.warning(
                "Skipping push notification for announcement %s: Firebase is not initialized.",
                announcement_id,
            )
            return

        raw_tokens = (
            User.objects.exclude(fcm_token__isnull=True)
            .exclude(fcm_token__exact="")
            .values_list("fcm_token", flat=True)
            .distinct()
        )
        tokens = list(dict.fromkeys(t.strip() for t in raw_tokens if isinstance(t, str) and t.strip()))

        if not tokens:
            logger.info("No devices registered for announcement %s.", announcement_id)
            return

        sender_fn = getattr(messaging, "send_each_for_multicast", None) or getattr(
            messaging, "send_multicast", None
        )
        if sender_fn is None:
            logger.error("Firebase messaging library does not expose a multicast send method.")
            return

        payload = {
            "click_action": "FLUTTER_NOTIFICATION_CLICK",
            "title": str(title or ""),
            "message_body": str(message_body or ""),
            "type": "announcement",
            "image": str(image_url or ""),
        }
        android_cfg = messaging.AndroidConfig(priority="high", ttl=0)

        total_success = 0
        total_failure = 0
        for start in range(0, len(tokens), _FCM_MULTICAST_LIMIT):
            batch = tokens[start:start + _FCM_MULTICAST_LIMIT]
            try:
                multicast = messaging.MulticastMessage(
                    data=payload,
                    tokens=batch,
                    android=android_cfg,
                )
                response = sender_fn(multicast)
                total_success += getattr(response, "success_count", 0)
                total_failure += getattr(response, "failure_count", 0)
            except Exception:
                logger.exception(
                    "Error sending announcement %s notification batch (%d..%d).",
                    announcement_id,
                    start,
                    start + len(batch),
                )

        logger.info(
            "Announcement %s push finished: %d succeeded, %d failed across %d unique token(s).",
            announcement_id,
            total_success,
            total_failure,
            len(tokens),
        )
    except Exception:
        logger.exception("Unexpected error dispatching push for announcement %s.", announcement_id)


@receiver(post_save, sender=Announcement)
def send_push_notification(sender, instance, created, **kwargs):
    """Send an FCM push notification after commit when a new active announcement is created."""
    if not (created and instance.is_active):
        return

    image_url = ""
    try:
        if instance.image:
            raw_url = instance.image.url
            if raw_url.startswith("http"):
                image_url = raw_url
            else:
                base_url = os.environ.get("BACKEND_URL", "https://api.dita.co.ke").rstrip("/")
                image_url = f"{base_url}{raw_url}"
    except Exception:
        logger.exception("Could not resolve image URL for announcement %s.", instance.pk)

    announcement_id = instance.pk
    title = instance.title
    message_body = instance.message
    transaction.on_commit(
        lambda: _dispatch_announcement_push(announcement_id, title, message_body, image_url)
    )
