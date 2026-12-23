from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Achievement, User, UserAchievement


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    """
    Custom admin interface for the User model, extending the default UserAdmin to include student-specific fields such as admission number, program, year of study, phone number, membership expiry, points, and FCM token.
    The list display and filter options are also customized to provide a better overview of student information in the Django admin panel.
    """

    list_display = (
        "username",
        "admission_number",
        "program",
        "is_active_member",
        "membership_expiry",
        "points",
        "fcm_token",
    )
    list_filter = ("membership_expiry", "program", "year_of_study", "is_staff")
    search_fields = ("username", "email", "admission_number", "phone_number")

    fieldsets = UserAdmin.fieldsets + (
        (
            "Student Details",
            {
                "fields": (
                    "admission_number",
                    "program",
                    "year_of_study",
                    "phone_number",
                    "membership_expiry",
                    "points",
                    "fcm_token",
                )
            },
        ),
    )


@admin.register(Achievement)
class AchievementAdmin(admin.ModelAdmin):
    """Custom admin interface for the Achievement model."""

    list_display = ("name", "points_threshold")


@admin.register(UserAchievement)
class UserAchievementAdmin(admin.ModelAdmin):
    """Custom admin interface for the UserAchievement model."""

    list_display = ("user", "achievement", "earned_at")
