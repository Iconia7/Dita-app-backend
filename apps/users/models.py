from datetime import timedelta

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


class User(AbstractUser):
    """Custom user model extending Django's AbstractUser."""

    fcm_token = models.CharField(max_length=255, blank=True, null=True)
    points = models.IntegerField(default=0)
    snake_high_score = models.IntegerField(default=0)
    snake_games_played = models.IntegerField(default=0)
    binary_wins_easy = models.IntegerField(default=0)
    binary_wins_medium = models.IntegerField(default=0)
    binary_wins_hard = models.IntegerField(default=0)
    binary_games_played = models.IntegerField(default=0)
    ram_levels_completed = models.IntegerField(default=0)
    ram_games_played = models.IntegerField(default=0)
    admission_number = models.CharField(max_length=20, unique=True, null=True, blank=True)
    program = models.CharField(max_length=100, null=True, blank=True)
    year_of_study = models.IntegerField(default=1)
    phone_number = models.CharField(max_length=15, unique=True, null=True, blank=True)
    avatar = models.ImageField(upload_to="avatars/", null=True, blank=True)
    membership_expiry = models.DateTimeField(null=True, blank=True)

    @property
    def attendance_percentage(self):
        """Calculate the attendance percentage based on attended events and total events."""
        from apps.events.models import Event

        # Events still to come can't have been missed yet
        total_events = Event.objects.filter(date__lte=timezone.now()).count()

        if total_events == 0:
            return 0

        # 'attended_events' is the related_name we set in the Event model
        attended_count = self.attended_events.count()

        # Calculate Percentage
        return min(100, int((attended_count / total_events) * 100))

    @property
    def is_active_member(self):
        """Check if the user's membership is still active based on the expiry date."""
        if self.membership_expiry and self.membership_expiry > timezone.now():
            return True
        return False


class PointsEntry(models.Model):
    """One change to a user's points. Written by a signal, so every change is dated."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="points_entries")
    amount = models.IntegerField()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    def __str__(self):
        return f"{self.user.username} {self.amount:+d}"


class SnakeGame(models.Model):
    """
    One game of Data Snake. The app sends the running score several times during a game,
    so the points already given for that game are kept here and only the difference is added.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="snake_games")
    session_id = models.CharField(max_length=64, blank=True, default="", help_text="Empty for older app versions")
    score = models.PositiveIntegerField(default=0)
    points = models.PositiveIntegerField(default=0)
    last_synced = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "session_id"], condition=~models.Q(session_id=""), name="unique_snake_session"
            )
        ]

    # An older app version sends no session id: a score that has not dropped, sent soon after, is the same game.
    SAME_GAME_WITHIN = timedelta(minutes=15)

    @classmethod
    def for_sync(cls, user, session_id, score):
        """Return (game, is_new) for a score sent by the app."""
        if session_id:
            return cls.objects.get_or_create(user=user, session_id=session_id)
        game = cls.objects.filter(user=user, session_id="").order_by("-last_synced", "-id").first()
        if game and score >= game.score and game.last_synced >= timezone.now() - cls.SAME_GAME_WITHIN:
            return game, False
        return cls.objects.create(user=user), True

    def __str__(self):
        return f"{self.user.username} scored {self.score}"


class Achievement(models.Model):
    """Model representing an achievement that users can earn."""

    name = models.CharField(max_length=100)
    description = models.TextField()
    icon_url = models.URLField(blank=True, null=True)
    points_threshold = models.IntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class UserAchievement(models.Model):
    """Model representing the achievements earned by users."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="achievements")
    achievement = models.ForeignKey(Achievement, on_delete=models.CASCADE)
    earned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        """Ensure that a user can earn a specific achievement only once."""

        unique_together = ("user", "achievement")

    def __str__(self):
        return f"{self.user.username} - {self.achievement.name}"


class PhoneOTP(models.Model):
    """Model to store OTP codes sent to users for password resets."""

    phone_number = models.CharField(max_length=15, unique=True)
    otp = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now=True)
    failed_attempts = models.IntegerField(default=0)

    def __str__(self):
        return self.phone_number

