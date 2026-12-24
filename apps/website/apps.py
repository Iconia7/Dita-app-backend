from django.apps import AppConfig


class WebsiteConfig(AppConfig):
    """What the public website (dita.co.ke) shows and collects."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.website"
    label = "website"
