from django.contrib import admin

from .models import ContactMessage, Leader, SiteSettings


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return super().has_add_permission(request) and not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Leader)
class LeaderAdmin(admin.ModelAdmin):
    list_display = ("name", "role", "group", "order", "is_active")
    list_editable = ("order", "is_active")
    list_filter = ("group", "is_active")
    search_fields = ("name", "role")


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "topic", "created_at", "is_handled")
    list_editable = ("is_handled",)
    list_filter = ("is_handled", "topic", "created_at")
    search_fields = ("name", "email", "message")
    readonly_fields = ("name", "email", "phone", "topic", "message", "created_at")

    def has_add_permission(self, request):
        return False
