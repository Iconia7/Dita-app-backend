from django.conf import settings
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from apps.events.models import Event
from apps.users.models import User

from .mail import send_email
from .models import Leader, SiteSettings
from .serializers import ContactMessageSerializer, LeaderSerializer


class SiteView(APIView):
    """Everything the public website shows apart from events: counts, leaders, contact details and links."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        now = timezone.now()
        site = SiteSettings.current()
        accounts = User.objects.filter(is_active=True)
        return Response({
            "stats": {
                "active_members": accounts.filter(membership_expiry__gt=now).count(),
                "app_students": accounts.exclude(admission_number__isnull=True).exclude(admission_number="").count(),
                "events_held": Event.objects.filter(date__lt=now).count() + site.earlier_events_held,
            },
            "leaders": LeaderSerializer(
                Leader.objects.filter(is_active=True), many=True, context={"request": request}
            ).data,
            "contact": {
                "email": site.contact_email,
                "phone": site.contact_phone,
                "phone_hours": site.phone_hours,
                "office": site.office,
            },
            "links": {"constitution": site.constitution_url, "past_projects": site.past_projects_url},
            "sends_emails": settings.EMAILS_ENABLED,
        })


class ContactThrottle(AnonRateThrottle):
    # Everyone on campus Wi-Fi shares one address
    scope = "contact"
    rate = "60/hour"


class ContactView(APIView):
    """Save a message from the website's contact form and pass it on by email."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ContactThrottle]

    def post(self, request):
        serializer = ContactMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message = serializer.save()
        send_email(
            f"Website message from {message.name}: {message.get_topic_display()}",
            to=SiteSettings.current().contact_email,
            reply_to=message.email,
            eyebrow="Website message",
            title=message.get_topic_display(),
            rows=[("Name", message.name), ("Email", message.email), ("Phone", message.phone or "Not given")],
            quote=message.message,
            note=f"Reply to this email to answer {message.name}.",
        )
        return Response({"message": "Message sent"}, status=status.HTTP_201_CREATED)
