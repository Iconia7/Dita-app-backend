from datetime import timedelta

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from apps.users.models import User

MEMBERSHIP_PERIOD = timedelta(days=120)


def extended_end(current_end, paid_at):
    """When a membership paid for at `paid_at` ends: days still left are kept, days already lapsed are not charged."""
    start = current_end if current_end and current_end > paid_at else paid_at
    return start + MEMBERSHIP_PERIOD


class Payment(models.Model):
    """
    Model representing a payment made by a student for club dues or event fees.
    It includes fields for the student, amount, phone number, MPESA receipt, external reference, status, and timestamp.
    """

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    phone_number = models.CharField(max_length=15)
    mpesa_receipt = models.CharField(max_length=50, null=True, blank=True, unique=True)
    external_reference = models.CharField(max_length=100, unique=True)
    checkout_request_id = models.CharField(max_length=100, null=True, blank=True, unique=True)
    merchant_request_id = models.CharField(max_length=100, null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    result_code = models.CharField(max_length=20, null=True, blank=True)
    result_description = models.CharField(max_length=255, null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    # Daraja result codes students can act on.
    FAILURE_REASONS = {
        "1": "insufficient_balance",
        "1001": "busy",
        "1019": "timeout",
        "1032": "cancelled",
        "1037": "timeout",
        "2001": "wrong_pin",
    }

    class Meta:
        ordering = ["timestamp", "id"]

    @property
    def failure_reason(self):
        """Short reason a payment failed, or None when it did not."""
        if self.status != "failed":
            return None
        return self.FAILURE_REASONS.get(self.result_code, "other")

    @transaction.atomic
    def complete(self, receipt=None):
        """Record that the money arrived and extend the student's membership. Does nothing the second time."""
        stored = Payment.objects.select_for_update().get(pk=self.pk)
        if stored.status == "completed":
            return False
        self.status = "completed"
        self.mpesa_receipt = receipt or stored.mpesa_receipt
        self.result_code = self.result_description = None
        self.save(update_fields=["status", "mpesa_receipt", "result_code", "result_description"])
        student = User.objects.select_for_update().get(pk=self.student_id)
        student.membership_expiry = extended_end(student.membership_expiry, timezone.now())
        student.save(update_fields=["membership_expiry"])
        return True

    def __str__(self):
        return f"{self.student.username} - {self.status}"


class PaidMemberManager(models.Manager):
    def get_queryset(self):
        """Everyone who has paid by M-Pesa, plus anyone staff gave an end date by hand (cash, for example)."""
        paid = Payment.objects.filter(student=models.OuterRef("pk"), status="completed")
        latest = paid.order_by("-timestamp", "-id")
        return (
            super()
            .get_queryset()
            .annotate(
                last_paid=models.Subquery(latest.values("timestamp")[:1]),
                last_amount=models.Subquery(latest.values("amount")[:1]),
                last_receipt=models.Subquery(latest.values("mpesa_receipt")[:1]),
            )
            .filter(models.Q(last_paid__isnull=False) | models.Q(membership_expiry__isnull=False))
        )


class PaidMember(User):
    """A student who has paid for membership. The same record as the user, listed for staff to check."""

    objects = PaidMemberManager()

    class Meta:
        proxy = True
        verbose_name = "paid member"
        verbose_name_plural = "paid members"

    def end_from_payments(self):
        """When membership should end going by the payments received, or None without any."""
        end = None
        for payment in self.payment_set.all():
            if payment.status == "completed":
                end = extended_end(end, payment.timestamp)
        return end

    @property
    def ends_too_early(self):
        """True when the stored end date gives less time than was paid for. Older renewals had this fault."""
        expected = self.end_from_payments()
        if expected is None:
            return False
        # A payment is dated when it was requested, a little before the money arrived
        return self.membership_expiry is None or self.membership_expiry < expected - timedelta(days=1)
