from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.academics.models import Semester

from .models import PointsEntry, SnakeGame, User


class PointsLedgerTests(TestCase):
    def test_every_change_is_recorded(self):
        user = User.objects.create(username="amina")
        self.assertEqual(PointsEntry.objects.count(), 0)
        user.points += 20
        user.save()
        user.program = "CS"
        user.save()
        user.points -= 5
        user.save(update_fields=["points"])
        self.assertEqual(list(PointsEntry.objects.order_by("id").values_list("amount", flat=True)), [20, -5])

    def test_game_points_are_recorded(self):
        user = User.objects.create(username="amina")
        client = APIClient()
        client.force_authenticate(user)
        response = client.post("/api/users/update_game_stats/", {"game_type": "ram", "points": 30}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PointsEntry.objects.get().amount, 30)


class LeaderboardTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.today = timezone.localdate()

    def student(self, name, *earned):
        """Create a student with (points, days ago) entries."""
        user = User.objects.create(username=name)
        for amount, days in earned:
            PointsEntry.objects.create(user=user, amount=amount, created_at=timezone.now() - timedelta(days=days))
        # update() bypasses the signal, so the entries above are the whole history
        User.objects.filter(pk=user.pk).update(points=sum(amount for amount, _ in earned))
        return user

    def board(self, query=""):
        return self.client.get(f"/api/leaderboard/{query}").data

    def semester(self, start, end):
        return Semester.objects.create(
            name="Semester 1",
            starts_on=self.today + timedelta(days=start),
            ends_on=self.today + timedelta(days=end),
        )

    def test_rank_change_over_the_last_week(self):
        self.student("amina", (100, 30))
        self.student("brian", (90, 30), (50, 1))
        self.student("cate", (10, 2))
        rows = [(r["username"], r["rank"], r["rank_change"]) for r in self.board()]
        self.assertEqual(rows, [("brian", 1, 1), ("amina", 2, -1), ("cate", 3, None)])

    def test_points_from_before_the_ledger_count_as_old(self):
        user = self.student("amina")
        User.objects.filter(pk=user.pk).update(points=70)
        self.assertEqual(self.board()[0]["rank_change"], 0)

    def test_semester_counts_only_the_semester(self):
        self.semester(-20, 20)
        self.student("amina", (100, 30), (5, 1))
        self.student("brian", (40, 10))
        rows = [(r["username"], r["points"]) for r in self.board("?period=semester")]
        self.assertEqual(rows, [("brian", 40), ("amina", 5)])
        self.assertEqual(self.board()[0]["username"], "amina")

    def test_semester_is_empty_between_semesters(self):
        self.semester(-60, -10)
        self.student("amina", (100, 30))
        self.assertEqual(self.board("?period=semester"), [])

    def test_signed_in_student_outside_the_top_is_added_with_real_rank(self):
        for i in range(24):
            self.student(f"s{i}", (100 - i, 30))
        me = User.objects.get(username="s23")
        self.assertEqual(len(self.board()), 20)
        self.client.force_authenticate(me)
        board = self.board()
        self.assertEqual(len(board), 21)
        self.assertEqual((board[-1]["username"], board[-1]["rank"]), ("s23", 24))


class SnakePointsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="amina")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def sync(self, score, session=None):
        body = {"game_type": "snake", "score": score, "high_score": score}
        if session:
            body["session_id"] = session
        response = self.client.post("/api/users/update_game_stats/", body, format="json")
        self.assertEqual(response.status_code, 200)
        return response.data["points_earned"]

    def totals(self):
        self.user.refresh_from_db()
        return self.user.points, self.user.snake_games_played, self.user.snake_high_score

    def test_one_game_pays_its_final_score_once(self):
        self.assertEqual([self.sync(s, "a") for s in (50, 100, 150, 175, 175)], [5, 5, 5, 2, 0])
        self.assertEqual(self.totals(), (17, 1, 175))

    def test_each_game_is_paid(self):
        self.sync(100, "a")
        self.sync(100, "b")
        self.sync(90, "a")  # an old request arriving late
        self.assertEqual(self.totals(), (20, 2, 100))

    def test_older_apps_without_a_session(self):
        self.assertEqual([self.sync(s) for s in (50, 100, 60, 120)], [5, 5, 6, 6])
        self.assertEqual(self.totals()[1], 2)
        SnakeGame.objects.update(last_synced=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.sync(200), 20)

    def test_one_game_is_capped(self):
        self.assertEqual(self.sync(5000, "a"), 200)
        self.assertEqual(self.sync(9000, "a"), 0)

    def test_nonsense_is_ignored(self):
        for score in ("abc", None, -50, [1]):
            self.assertEqual(self.sync(score, "a"), 0)
        self.assertEqual(self.totals()[0], 0)


class AccountTests(TestCase):
    def setUp(self):
        self.amina = User.objects.create_user("amina", password="river-Stone-42", points=10)
        self.brian = User.objects.create_user("brian", password="other-Stone-42", fcm_token="phone-1")
        self.client = APIClient()
        self.client.force_authenticate(self.amina)

    def test_only_their_own_account(self):
        url = f"/api/users/{self.brian.pk}/"
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(url, {"email": "x@example.com"}, format="json").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/users/{self.amina.pk}/").status_code, 405)
        self.assertEqual([u["username"] for u in self.client.get("/api/users/").data], ["amina"])

    def test_points_cannot_be_set(self):
        self.client.patch(f"/api/users/{self.amina.pk}/", {"points": 9999}, format="json")
        self.amina.refresh_from_db()
        self.assertEqual(self.amina.points, 10)

    def test_saving_the_profile_as_the_app_does(self):
        for user in (self.amina, self.brian):
            self.client.force_authenticate(user)
            body = {
                "admission_number": "",
                "program": "BSc Applied Computer Science",
                "year_of_study": 3,
                "phone_number": "",
                "email": f"{user.username}@example.com",
            }
            response = self.client.put(f"/api/users/{user.pk}/", body, format="json")
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data["year_of_study"], 3)

    def test_a_phone_notifies_its_latest_user(self):
        self.client.patch(f"/api/users/{self.amina.pk}/", {"fcm_token": "phone-1"}, format="json")
        self.brian.refresh_from_db()
        self.assertIsNone(self.brian.fcm_token)

    def test_registering_without_a_phone_twice(self):
        for name in ("cate", "dan"):
            body = {"username": name, "password": "river-Stone-42", "phone_number": "", "admission_number": ""}
            self.assertEqual(APIClient().post("/api/register/", body, format="json").status_code, 201)

    def test_login_with_an_email_two_accounts_share(self):
        User.objects.update(email="shared@example.com")
        for user, password in ((self.amina, "river-Stone-42"), (self.brian, "other-Stone-42")):
            response = APIClient().post(
                "/api/login/", {"username": "shared@example.com", "password": password}, format="json"
            )
            self.assertEqual(response.data["username"], user.username)
        response = APIClient().post(
            "/api/login/", {"username": "shared@example.com", "password": "wrong"}, format="json"
        )
        self.assertEqual(response.status_code, 401)
