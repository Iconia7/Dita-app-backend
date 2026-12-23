from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Exam(models.Model):
    """Model representing an exam schedule for a course, including fields for course code, title, date, end time, venue, and duration in hours."""

    course_code = models.CharField(max_length=50)
    title = models.CharField(max_length=200, blank=True, null=True)
    date = models.DateTimeField()
    end_time = models.TimeField(null=True, blank=True)
    venue = models.CharField(max_length=100)
    duration_hours = models.DecimalField(max_digits=4, decimal_places=2, default=2.0)

    def __str__(self):
        return f"{self.course_code} - {self.date.strftime('%d %b %H:%M')}"


class Task(models.Model):
    """Model representing a task for a user, including fields for title, description, due date, and completion status."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, null=True)
    due_date = models.DateTimeField()
    is_completed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.title} - {self.user.username}"


class Resource(models.Model):
    """
    Model representing a resource for students, including fields for title, resource type, link, file upload, and description.
    The resource type is defined by a set of choices to categorize the type of resource being provided.
    """

    TYPE_CHOICES = [
        ("PDF", "PDF Document"),
        ("PPT", "Presentation (PPT/Slides)"),
        ("DOC", "Word Document"),
        ("XLS", "Excel Spreadsheet"),
        ("IMG", "Image"),
        ("ZIP", "Zip Archive"),
        ("LINK", "External Link"),
    ]
    title = models.CharField(max_length=200)
    resource_type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    link = models.URLField(help_text="Link to Google Drive or Website", blank=True, null=True)
    file = models.FileField(upload_to="resources/", blank=True, null=True)
    description = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return self.title


class AppUpdate(models.Model):
    """Model representing an update for the application, including version code, release notes, APK file, and mandatory status."""

    version_code = models.IntegerField(unique=True)
    release_notes = models.TextField()
    apk_file = models.FileField(upload_to="updates/")
    is_mandatory = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version_code"]

    def __str__(self):
        return f"Version {self.version_code}"


class Semester(models.Model):
    """A teaching semester. Its dates drive the week number and the semester leaderboard."""

    name = models.CharField(max_length=60, help_text='For example "Semester 1"')
    starts_on = models.DateField(help_text="First day of week 1")
    ends_on = models.DateField(help_text="Last day of the final week")

    class Meta:
        ordering = ["-starts_on"]

    def __str__(self):
        return f"{self.name} ({self.starts_on} to {self.ends_on})"

    def clean(self):
        """Reject a semester that ends before it starts."""
        if self.starts_on and self.ends_on and self.ends_on <= self.starts_on:
            raise ValidationError({"ends_on": "The semester must end after it starts."})

    @classmethod
    def current(cls):
        """Return the semester running today, or None between semesters."""
        today = timezone.localdate()
        return cls.objects.filter(starts_on__lte=today, ends_on__gte=today).first()


class AppConfig(models.Model):
    """Model representing application configuration settings, such as system message and maintenance status."""

    system_message = models.TextField(blank=True, null=True)
    is_under_maintenance = models.BooleanField(default=False)
    expected_back = models.DateTimeField(
        blank=True, null=True, help_text="When maintenance should end. Shown to students; leave empty if unknown."
    )
    min_version_required = models.IntegerField(default=1)

    def __str__(self):
        return "App Configuration"
