from django.db import models


class SiteSettings(models.Model):
    """The website's contact details and links. There is only ever one row."""

    contact_email = models.EmailField(default="dita@daystar.ac.ke")
    contact_phone = models.CharField(max_length=25, blank=True, help_text="Left empty, the website shows no phone.")
    phone_hours = models.CharField(max_length=80, blank=True, help_text='For example "Mon–Fri, 8am to 5pm".')
    office = models.CharField(max_length=150, default="Athi River Campus, ICT Building")
    constitution_url = models.URLField(blank=True, help_text="Left empty, the website leaves the link out.")
    past_projects_url = models.URLField(blank=True, help_text="Left empty, the website leaves the link out.")
    earlier_events_held = models.PositiveIntegerField(
        default=0, help_text="Events held before they were recorded here. Added to the number the website shows."
    )

    class Meta:
        verbose_name = "website settings"
        verbose_name_plural = "website settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def current(cls):
        """The saved settings, or the defaults when none are saved yet."""
        return cls.objects.filter(pk=1).first() or cls()

    def __str__(self):
        return "Website settings"


class Leader(models.Model):
    """One person on the website's leadership page."""

    UNIVERSITY = "university"
    COUNCIL = "council"
    GROUP_CHOICES = [(UNIVERSITY, "University leadership"), (COUNCIL, "Executive council")]

    group = models.CharField(max_length=20, choices=GROUP_CHOICES, default=COUNCIL)
    name = models.CharField(max_length=120)
    role = models.CharField(max_length=120)
    bio = models.CharField(max_length=250, blank=True, help_text="One sentence. Shown for university leadership.")
    photo = models.ImageField(upload_to="leaders/", blank=True, null=True)
    linkedin_url = models.URLField(blank=True)
    github_url = models.URLField(blank=True)
    order = models.PositiveSmallIntegerField(default=0, help_text="Lower numbers come first.")
    is_active = models.BooleanField(default=True, help_text="Untick when their term ends.")

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.name} ({self.role})"


class ContactMessage(models.Model):
    """A message sent from the website's contact form."""

    TOPIC_CHOICES = [
        ("general", "General inquiry"),
        ("membership", "Membership"),
        ("partnership", "Partnership"),
        ("events", "Event registration"),
    ]

    name = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=25, blank=True)
    topic = models.CharField(max_length=20, choices=TOPIC_CHOICES, default="general")
    message = models.TextField(max_length=4000)
    is_handled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name}: {self.get_topic_display()}"
