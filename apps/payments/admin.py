from datetime import timedelta

from django.contrib import admin, messages
from django.db.models import Exists, OuterRef
from django.utils import timezone

from import_export import fields, resources
from import_export.admin import ExportMixin

from apps.academics.models import Semester

from .models import PaidMember, Payment


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    """
    Every payment, including pending and failed ones. Setting a payment to Completed, here or with the action,
    extends the student's membership, so cash can be recorded by adding a completed payment.
    """

    list_display = ("student", "amount", "phone_number", "checkout_request_id", "status", "timestamp", "mpesa_receipt")
    list_filter = ("status", "timestamp")
    search_fields = (
        "student__username",
        "student__admission_number",
        "phone_number",
        "mpesa_receipt",
        "external_reference",
        "checkout_request_id",
    )
    autocomplete_fields = ("student",)
    ordering = ("-timestamp", "-id")
    actions = ["mark_received"]

    def save_model(self, request, obj, form, change):
        """Extend the membership when staff set a payment to Completed."""
        if obj.status == "completed" and "status" in form.changed_data:
            obj.status = Payment.objects.values_list("status", flat=True).get(pk=obj.pk) if change else "pending"
            super().save_model(request, obj, form, change)
            obj.complete(obj.mpesa_receipt)
        else:
            super().save_model(request, obj, form, change)

    @admin.action(description="Mark as received and extend membership", permissions=["change"])
    def mark_received(self, request, queryset):
        done = sum(payment.complete() for payment in queryset)
        self.message_user(request, f"{done} payment(s) marked as received.", messages.SUCCESS)


class MembershipFilter(admin.SimpleListFilter):
    title = "membership"
    parameter_name = "membership"

    def lookups(self, request, model_admin):
        return [
            ("active", "Active"),
            ("ending", "Ends within 14 days"),
            ("expired", "Expired"),
            ("short", "Got less time than paid for"),
        ]

    def queryset(self, request, queryset):
        now = timezone.now()
        if self.value() == "active":
            return queryset.filter(membership_expiry__gt=now)
        if self.value() == "ending":
            return queryset.filter(membership_expiry__gt=now, membership_expiry__lte=now + timedelta(days=14))
        if self.value() == "expired":
            return queryset.exclude(membership_expiry__gt=now)
        if self.value() == "short":
            short = [m.pk for m in queryset.prefetch_related("payment_set") if m.ends_too_early]
            return queryset.filter(pk__in=short)
        return queryset


class PaidFilter(admin.SimpleListFilter):
    title = "paid"
    parameter_name = "paid"

    def lookups(self, request, model_admin):
        periods = [("7", "In the last 7 days"), ("30", "In the last 30 days")]
        semester = Semester.current()
        if semester:
            periods.append(("semester", f"This semester ({semester.name})"))
        return periods + [("none", "No payment on record")]

    def queryset(self, request, queryset):
        if self.value() == "none":
            return queryset.filter(last_paid__isnull=True)
        paid = Payment.objects.filter(student=OuterRef("pk"), status="completed")
        if self.value() in ("7", "30"):
            paid = paid.filter(timestamp__gte=timezone.now() - timedelta(days=int(self.value())))
        elif self.value() == "semester" and (semester := Semester.current()):
            paid = paid.filter(timestamp__date__gte=semester.starts_on, timestamp__date__lte=semester.ends_on)
        else:
            return queryset
        return queryset.filter(Exists(paid))


def _day(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d") if moment else ""


class PaidMemberResource(resources.ModelResource):
    """Columns of the downloaded list."""

    status = fields.Field(column_name="status")
    membership_ends = fields.Field(column_name="membership_ends")
    last_paid = fields.Field(column_name="last_paid")
    amount = fields.Field(column_name="amount")
    mpesa_receipt = fields.Field(column_name="mpesa_receipt")

    class Meta:
        model = PaidMember
        fields = export_order = (
            "username",
            "admission_number",
            "phone_number",
            "email",
            "program",
            "year_of_study",
            "status",
            "membership_ends",
            "last_paid",
            "amount",
            "mpesa_receipt",
        )

    def dehydrate_status(self, member):
        return "Active" if member.is_active_member else "Expired"

    def dehydrate_membership_ends(self, member):
        return _day(member.membership_expiry)

    def dehydrate_last_paid(self, member):
        return _day(member.last_paid)

    def dehydrate_amount(self, member):
        return member.last_amount if member.last_amount is not None else ""

    def dehydrate_mpesa_receipt(self, member):
        return member.last_receipt or ""


class PaymentInline(admin.TabularInline):
    """A member's payments, for reading only."""

    model = Payment
    extra = 0
    can_delete = False
    ordering = ("-timestamp", "-id")
    fields = readonly_fields = ("timestamp", "amount", "phone_number", "status", "mpesa_receipt")

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PaidMember)
class PaidMemberAdmin(ExportMixin, admin.ModelAdmin):
    """
    The list staff check members against. It is read-only: payments are changed under Payments,
    and the filters and search also apply to the downloaded file.
    """

    resource_classes = [PaidMemberResource]
    list_display = (
        "username",
        "admission_number",
        "phone_number",
        "program",
        "active",
        "membership_expiry",
        "paid_on",
        "amount",
        "receipt",
    )
    list_filter = (MembershipFilter, PaidFilter, "program", "year_of_study")
    search_fields = ("username", "email", "admission_number", "phone_number", "payment__mpesa_receipt")
    ordering = ("username",)
    list_per_page = 50
    fields = (
        "username",
        "admission_number",
        "email",
        "phone_number",
        "program",
        "year_of_study",
        "active",
        "membership_expiry",
    )
    readonly_fields = fields
    inlines = [PaymentInline]
    actions = ["give_paid_time"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_correct_permission(self, request):
        """Changing an end date needs the right to change users."""
        return request.user.has_perm("users.change_user")

    @admin.display(description="Active", boolean=True)
    def active(self, member):
        return member.is_active_member

    @admin.display(description="Last paid", ordering="last_paid")
    def paid_on(self, member):
        return member.last_paid

    @admin.display(description="Amount", ordering="last_amount")
    def amount(self, member):
        return member.last_amount

    @admin.display(description="M-Pesa receipt", ordering="last_receipt")
    def receipt(self, member):
        return member.last_receipt

    @admin.action(description="Give the full time paid for", permissions=["correct"])
    def give_paid_time(self, request, queryset):
        """Move the end date of members the old renewal fault short-changed."""
        done = 0
        for member in queryset.prefetch_related("payment_set"):
            if member.ends_too_early:
                member.membership_expiry = member.end_from_payments()
                member.save(update_fields=["membership_expiry"])
                self.log_change(request, member, "Set the membership end date from the payments received.")
                done += 1
        self.message_user(request, f"{done} end date(s) corrected.", messages.SUCCESS)
