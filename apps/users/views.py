import os
import hmac
import logging
import secrets
import requests
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.contrib.auth.password_validation import validate_password

from firebase_admin import auth
from rest_framework import generics, mixins, permissions, viewsets
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.views import TokenObtainPairView

from apps.academics.models import Semester

from .models import Achievement, PhoneOTP, PointsEntry, SnakeGame, User, UserAchievement
from .serializers import (
    AchievementSerializer,
    MyTokenObtainPairSerializer,
    RegisterSerializer,
    UserAchievementSerializer,
    UserSerializer,
)


logger = logging.getLogger(__name__)


class LoginThrottle(AnonRateThrottle):
    """Slow down password guessing on one account without blocking everyone else on the campus network."""

    scope = "login"
    rate = "30/hour"

    def get_cache_key(self, request, view):
        account = str(request.data.get("username") or "").strip().lower()
        return self.cache_format % {"scope": self.scope, "ident": f"{self.get_ident(request)}:{account}"}


class MyTokenObtainPairView(TokenObtainPairView):
    """
    Custom view for obtaining JWT tokens, using the MyTokenObtainPairSerializer
    to allow login with either username or admission number.
    """

    serializer_class = MyTokenObtainPairSerializer
    throttle_classes = [LoginThrottle]


class RegisterView(generics.CreateAPIView):
    """View for user registration, allowing new users to create an account."""

    queryset = User.objects.all()
    permission_classes = [AllowAny]
    serializer_class = RegisterSerializer


MAX_GAME_POINTS = 200


def _as_int(value):
    """A whole number from the app, or 0 when it is missing or not a number."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


class UserViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet
):
    """Students see and edit their own profile only. Staff can reach everyone's."""

    queryset = User.objects.all()
    serializer_class = UserSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        """Override the get_queryset method to allow filtering users by username or admission number using query parameters."""
        queryset = User.objects.all().order_by("id")
        if not self.request.user.is_staff:
            queryset = queryset.filter(pk=self.request.user.pk)
        search_term = self.request.query_params.get("username")
        if search_term is not None:
            queryset = queryset.filter(Q(username__iexact=search_term) | Q(admission_number__iexact=search_term))
        return queryset

    def update(self, request, *args, **kwargs):
        """The app sends only the fields it edits, even with PUT."""
        kwargs["partial"] = True
        return super().update(request, *args, **kwargs)

    def perform_update(self, serializer):
        """Save the profile. A phone's notification token belongs to whoever signed in on it last."""
        token = serializer.validated_data.get("fcm_token")
        if token:
            User.objects.filter(fcm_token=token).exclude(pk=serializer.instance.pk).update(fcm_token=None)
        serializer.save()

    @action(detail=False, methods=["post"], permission_classes=[IsAuthenticated])
    @transaction.atomic
    def update_game_stats(self, request):
        """Custom action to update user game statistics and points based on the game type and results."""
        # Locked so two results arriving together are both counted
        user = User.objects.select_for_update().get(pk=request.user.pk)
        game_type = request.data.get("game_type")
        points_earned = 0

        # Update stats and calculate points based on the game type and results
        if game_type == "snake":
            # The app sends the running score several times a game, so add only what is new since last time.
            score = min(max(0, _as_int(request.data.get("score"))), 1_000_000)
            session_id = str(request.data.get("session_id") or "")[:64]
            game, is_new = SnakeGame.for_sync(user, session_id, score)
            game_points = min(score // 10, MAX_GAME_POINTS)
            points_earned = max(0, game_points - game.points)
            game.points += points_earned
            game.score = max(game.score, score)
            game.last_synced = timezone.now()
            game.save()
            user.snake_high_score = max(user.snake_high_score, game.score)
            user.snake_games_played += is_new

        # Update stats and calculate points for binary game based on difficulty and results
        elif game_type == "binary":
            difficulty = request.data.get("difficulty")
            won = request.data.get("won", False)
            draw = request.data.get("draw", False)
            user.binary_games_played += 1
            if won:
                if difficulty == "easy":
                    user.binary_wins_easy += 1
                    points_earned = 10
                elif difficulty == "medium":
                    user.binary_wins_medium += 1
                    points_earned = 20
                elif difficulty == "hard":
                    user.binary_wins_hard += 1
                    points_earned = 30
            elif draw:
                points_earned = 5

        # Update stats and calculate points for RAM game based on levels completed and results
        elif game_type == "ram":
            levels = min(max(0, _as_int(request.data.get("levels_completed"))), 1_000_000)
            points_earned = _as_int(request.data.get("points"))
            user.ram_levels_completed = max(user.ram_levels_completed, levels)
            user.ram_games_played += 1

        # Prevent absurd point injections (Cheat Prevention)
        points_earned = min(max(0, points_earned), MAX_GAME_POINTS)

        user.points += points_earned
        user.save(
            update_fields=[
                "points",
                "snake_high_score",
                "snake_games_played",
                "binary_wins_easy",
                "binary_wins_medium",
                "binary_wins_hard",
                "binary_games_played",
                "ram_levels_completed",
                "ram_games_played",
            ]
        )

        return Response(
            {
                "message": f"Game stats updated. +{points_earned} points awarded.",
                "points_earned": points_earned,
                "total_points": user.points,
                "stats": {
                    "snake_high_score": user.snake_high_score,
                    "binary_wins_hard": user.binary_wins_hard,
                    "binary_total_wins": user.binary_wins_easy + user.binary_wins_medium + user.binary_wins_hard,
                },
            }
        )


LEADERBOARD_SIZE = 20
RANK_CHANGE_WINDOW = timedelta(days=7)


def _ranked(points_by_user):
    """User ids with points, best first. Ties keep a stable order."""
    scored = [(user_id, points) for user_id, points in points_by_user.items() if points > 0]
    return [user_id for user_id, _ in sorted(scored, key=lambda pair: (-pair[1], pair[0]))]


def _sum_by_user(entries):
    return dict(entries.values_list("user").annotate(total=Sum("amount")))


@api_view(["GET"])
@permission_classes([AllowAny])
def get_leaderboard(request):
    """
    API view to retrieve the top 20 students by points.

    `?period=semester` counts only points earned in the running semester. `rank_change` is the number of
    places gained in the last seven days (null for someone who was not ranked then). A signed-in student
    outside the top 20 is added at the end with their real rank.
    """
    entries = PointsEntry.objects.all()
    if request.query_params.get("period") == "semester":
        semester = Semester.current()
        if semester is None:
            return Response([])
        entries = entries.filter(created_at__date__gte=semester.starts_on, created_at__date__lte=semester.ends_on)
        totals = _sum_by_user(entries)
    else:
        totals = dict(User.objects.filter(points__gt=0).values_list("id", "points"))

    recent = _sum_by_user(entries.filter(created_at__gte=timezone.now() - RANK_CHANGE_WINDOW))
    # Someone may have dropped to zero since, so look at everyone who appears in either set.
    before = {user_id: totals.get(user_id, 0) - recent.get(user_id, 0) for user_id in totals.keys() | recent.keys()}
    ranking = _ranked(totals)
    ranks = {user_id: rank for rank, user_id in enumerate(ranking, start=1)}
    old_ranks = {user_id: rank for rank, user_id in enumerate(_ranked(before), start=1)}

    shown = ranking[:LEADERBOARD_SIZE]
    if request.user.is_authenticated and ranks.get(request.user.id, 0) > LEADERBOARD_SIZE:
        shown.append(request.user.id)

    users = User.objects.in_bulk(shown)
    data = []
    for user_id in shown:
        user = users[user_id]
        avatar_url = user.avatar.url if user.avatar else None
        if avatar_url and not avatar_url.startswith("http"):
            avatar_url = request.build_absolute_uri(avatar_url)
        data.append(
            {
                "rank": ranks[user_id],
                "rank_change": old_ranks[user_id] - ranks[user_id] if user_id in old_ranks else None,
                "username": user.username,
                "program": user.program,
                "points": totals[user_id],
                "avatar": avatar_url,
            }
        )
    return Response(data)


@api_view(["POST"])
@permission_classes([AllowAny])
@authentication_classes([])
def reset_password_phone(request):
    """API view to reset a user's password using their phone number, with Firebase token verification for security."""
    new_password = request.data.get("new_password")
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return Response({"error": "Missing or Invalid Firebase Token"}, status=401)

    id_token = auth_header.split(" ")[1]
    verified_phone = None
    try:
        decoded_token = auth.verify_id_token(id_token)
        verified_phone = decoded_token.get("phone_number")
    except Exception as e:
        print(f"Token Verification Failed: {e}")
        return Response({"error": "Invalid or Expired Security Token"}, status=401)

    if not verified_phone:
        return Response({"error": "Could not identify phone number from token"}, status=400)

    user = User.objects.filter(phone_number=verified_phone).first()
    if not user and verified_phone.startswith("+254"):
        local_format = "0" + verified_phone[4:]
        user = User.objects.filter(phone_number=local_format).first()

    if not user:
        return Response({"error": f"No student found with number {verified_phone}"}, status=404)
    if not new_password:
        return Response({"error": "New password is required"}, status=400)
    try:
        validate_password(new_password, user)
    except ValidationError as e:
        return Response({"error": " ".join(e.messages)}, status=400)

    user.set_password(new_password)
    user.save(update_fields=["password"])
    return Response({"message": "Password reset successfully!"})


def format_phone_number(phone):
    """Formats a phone number to E.164 international format (+254...) for Kenya."""
    phone = phone.strip()
    if phone.startswith('+'):
        return phone
    if phone.startswith('0'):
        return '+254' + phone[1:]
    if len(phone) == 9 and (phone.startswith('7') or phone.startswith('1')):
        return '+254' + phone
    return phone


def get_user_by_phone(phone_number):
    """Finds a user by phone number using formatted international or local zero format."""
    formatted = format_phone_number(phone_number)
    user = User.objects.filter(phone_number=formatted).first()
    if not user and formatted.startswith("+254"):
        local_format = "0" + formatted[4:]
        user = User.objects.filter(phone_number=local_format).first()
    return user


def send_otp_sms(phone_number, otp):
    """Sends an OTP code via Africa's Talking SMS API."""
    api_key = os.environ.get("AFRICAS_TALKING_API_KEY")
    username = os.environ.get("AFRICAS_TALKING_USERNAME", "sandbox")
    sender_id = os.environ.get("AFRICAS_TALKING_SENDER_ID")
    is_sandbox = os.environ.get("AFRICAS_TALKING_IS_SANDBOX", "True").lower() == "true"

    if not api_key:
        if not settings.DEBUG:
            logger.error("AFRICAS_TALKING_API_KEY is not set, so password reset codes can't be sent.")
            return False
        # Without an API key, show the code to the developer instead of texting it
        print(f"SMS OTP for {phone_number}: {otp}")
        return True

    url = (
        "https://api.sandbox.africastalking.com/version1/messaging"
        if is_sandbox
        else "https://api.africastalking.com/version1/messaging"
    )

    headers = {
        "apiKey": api_key,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json"
    }

    message = f"Your DITA password reset code is {otp}. Valid for 10 minutes."

    data = {
        "username": username,
        "to": phone_number,
        "message": message,
    }
    if sender_id:
        data["from"] = sender_id

    try:
        response = requests.post(url, headers=headers, data=data, timeout=15)
        if response.status_code in [200, 201]:
            print(f"Africa's Talking SMS API success: {response.json()}")
            return True
        else:
            print(f"Africa's Talking SMS API failed with status {response.status_code}: {response.text}")
            return False
    except Exception as e:
        print(f"Exception while sending SMS via Africa's Talking: {e}")
        return False


class OTPNetworkThrottle(AnonRateThrottle):
    """Limit codes requested from one network. Everyone on campus Wi-Fi shares an address."""

    scope = "otp_network"
    rate = "60/hour"


class OTPPhoneThrottle(AnonRateThrottle):
    """Limit codes sent to one phone number."""

    scope = "otp_phone"
    rate = "5/hour"

    def get_cache_key(self, request, view):
        phone = format_phone_number(str(request.data.get("phone_number") or ""))
        return self.cache_format % {"scope": self.scope, "ident": phone}


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([OTPNetworkThrottle, OTPPhoneThrottle])
def request_otp(request):
    """API view to request a password reset OTP, sent via Africa's Talking SMS."""
    phone_number = request.data.get("phone_number")
    if not phone_number:
        return Response({"error": "Phone number is required"}, status=400)

    phone_number = str(phone_number).strip()
    user = get_user_by_phone(phone_number)
    if not user:
        return Response({"error": "No student found with this phone number"}, status=404)

    # Format recipient for Africa's Talking
    formatted_recipient = format_phone_number(phone_number)

    # Check 60-second cooldown per phone number to prevent SMS flooding
    existing_otp = PhoneOTP.objects.filter(phone_number=formatted_recipient).first()
    if existing_otp and timezone.now() < existing_otp.created_at + timedelta(seconds=60):
        return Response(
            {"error": "Please wait 60 seconds before requesting another code."},
            status=429
        )

    # Generate a random 6-digit OTP
    otp = str(secrets.randbelow(900000) + 100000)

    # Send the OTP via Africa's Talking
    success = send_otp_sms(formatted_recipient, otp)

    if not success:
        return Response({"error": "Failed to send SMS. Please try again later."}, status=500)

    # Save or update the OTP in the database (resetting failed attempts to 0)
    PhoneOTP.objects.update_or_create(
        phone_number=formatted_recipient,
        defaults={"otp": otp, "created_at": timezone.now(), "failed_attempts": 0}
    )

    return Response({"message": "OTP sent successfully via SMS!"})


@api_view(["POST"])
@permission_classes([AllowAny])
def reset_password_otp(request):
    """API view to verify the OTP and update the user's password with strength validation."""
    phone_number = request.data.get("phone_number")
    otp = request.data.get("otp")
    new_password = request.data.get("new_password")

    if not phone_number or not otp or not new_password:
        return Response({"error": "Phone number, OTP, and new password are required"}, status=400)

    phone_number = str(phone_number).strip()
    otp = str(otp).strip()
    new_password = str(new_password).strip()

    formatted_phone = format_phone_number(phone_number)

    otp_record = PhoneOTP.objects.filter(phone_number=formatted_phone).first()
    if not otp_record:
        return Response({"error": "No OTP requested for this phone number"}, status=400)

    # Check expiration (10 minutes)
    if timezone.now() > otp_record.created_at + timedelta(minutes=10):
        otp_record.delete()
        return Response({"error": "OTP has expired. Please request a new one."}, status=400)

    user = get_user_by_phone(formatted_phone)
    if not user:
        return Response({"error": "No student found with this phone number"}, status=404)

    # Verify match and handle brute-force protection
    if otp_record.otp != otp:
        otp_record.failed_attempts += 1
        if otp_record.failed_attempts >= 3:
            otp_record.delete()
            return Response(
                {"error": "Too many failed attempts. This code is now invalid. Please request a new one."},
                status=400
            )
        else:
            otp_record.save()
            remaining = 3 - otp_record.failed_attempts
            return Response(
                {"error": f"Invalid OTP. {remaining} attempt(s) remaining."},
                status=400
            )

    # Validate new password strength
    try:
        validate_password(new_password, user)
    except ValidationError as e:
        return Response({"error": " ".join(e.messages)}, status=400)

    # Update password
    user.set_password(new_password)
    user.save(update_fields=["password"])

    # Clean up OTP record
    otp_record.delete()

    return Response({"message": "Password reset successfully!"})




@api_view(["POST"])
@permission_classes([IsAuthenticated])
def change_password(request):
    """API view to allow authenticated users to change their password by providing the old password and a new password, with validation for security."""
    user = request.user
    old_pass = request.data.get("old_password")
    new_pass = request.data.get("new_password")

    if not old_pass or not new_pass:
        return Response({"error": "Missing fields"}, status=400)
    if not user.check_password(old_pass):
        return Response({"error": "Wrong old password"}, status=400)

    user.set_password(new_pass)
    user.save(update_fields=["password"])
    return Response({"message": "Password updated successfully!"})


class AchievementViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for retrieving achievement information, allowing users to view available achievements and their details."""

    queryset = Achievement.objects.all()
    serializer_class = AchievementSerializer
    permission_classes = [permissions.IsAuthenticated]


class UserAchievementViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for retrieving the achievements earned by the authenticated user, including details of each achievement."""

    serializer_class = UserAchievementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        """Override the get_queryset method to return only the achievements earned by the authenticated user."""
        return UserAchievement.objects.filter(user=self.request.user)


@api_view(["GET"])
@permission_classes([AllowAny])
def verify_voter(request):
    """
    Internal API view to verify if a student is a user of the DITA App by admission number.
    Uses an internal key for security.
    """
    internal_key = os.environ.get("INTERNAL_API_KEY")
    client_key = request.headers.get("X-Internal-Key")
    
    if not internal_key or not client_key or not hmac.compare_digest(client_key, internal_key):
        return Response({"error": "Forbidden"}, status=403)

    admission_number = request.query_params.get("admission_number")
    if not admission_number:
        return Response({"error": "Admission number is required"}, status=400)

    # We check if the user exists in the app database
    user = User.objects.filter(admission_number__iexact=admission_number.strip(), is_active=True).first()

    if not user:
        return Response({"is_user": False, "reason": "not_found"})

    return Response({
        "is_user": True,
        "username": user.username,
        "admission_number": user.admission_number,
        "is_member": user.is_active_member,
        # The student email on the account, if it is one, so nobody can vote with someone else's number
        "email": user.email.lower() if user.email.lower().endswith("@daystar.ac.ke") else None,
    })
