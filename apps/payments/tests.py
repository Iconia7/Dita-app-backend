from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.users.models import User

from .models import MEMBERSHIP_PERIOD, PaidMember, Payment


@mock.patch.dict("os.environ", {"MPESA_CALLBACK_SECRET": "test-secret"})
class PaymentOutcomeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="amina")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        reply = {"CheckoutRequestID": "ws_1", "MerchantRequestID": "m_1"}
        with mock.patch("apps.payments.views.initiate_stk_push", return_value=reply):
            self.payment_id = self.client.post("/api/pay/", {"phone": "0712345678"}, format="json").data["payment_id"]

    def callback(self, code, description="", items=(), checkout="ws_1"):
        body = {"CheckoutRequestID": checkout, "ResultCode": code, "ResultDesc": description}
        if items:
            body["CallbackMetadata"] = {"Item": [{"Name": k, "Value": v} for k, v in items]}
        return APIClient().post(
            "/api/mpesa/callback/?token=test-secret", {"Body": {"stkCallback": body}}, format="json"
        )

    def payment(self):
        return self.client.get(f"/api/history/{self.payment_id}/").data

    def test_pending_until_the_callback(self):
        self.assertEqual(self.payment()["status"], "pending")
        self.assertIsNone(self.payment()["failure_reason"])

    def test_receipt_after_success(self):
        self.callback(0, items=[("MpesaReceiptNumber", "TLN4K8Q2XA"), ("PhoneNumber", 254712345678)])
        self.assertEqual(self.payment()["status"], "completed")
        self.assertEqual(self.payment()["mpesa_receipt"], "TLN4K8Q2XA")
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active_member)

    def test_failure_reasons(self):
        cases = {1: "insufficient_balance", 1032: "cancelled", 1037: "timeout", 2001: "wrong_pin", 9999: "other"}
        for code, reason in cases.items():
            with self.subTest(code=code):
                Payment.objects.update(status="pending", result_code=None)
                self.callback(code, "Declined")
                self.assertEqual(self.payment()["status"], "failed")
                self.assertEqual(self.payment()["failure_reason"], reason)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active_member)

    def test_failure_never_undoes_a_completed_payment(self):
        self.callback(0, items=[("MpesaReceiptNumber", "TLN4K8Q2XA")])
        self.callback(1032)
        self.assertEqual(self.payment()["status"], "completed")

    def test_failure_for_another_checkout_is_ignored(self):
        self.callback(1032, checkout="ws_other")
        self.assertEqual(self.payment()["status"], "pending")

    def test_other_students_cannot_see_it(self):
        other = APIClient()
        other.force_authenticate(User.objects.create(username="brian"))
        self.assertEqual(other.get(f"/api/history/{self.payment_id}/").status_code, 404)

    def ends_in(self):
        self.user.refresh_from_db()
        return self.user.membership_expiry - timezone.now()

    def pay(self, receipt="TLN4K8Q2XA"):
        self.callback(0, items=[("MpesaReceiptNumber", receipt), ("PhoneNumber", 254712345678)])

    def test_renewing_after_it_lapsed_gives_the_full_time(self):
        self.user.membership_expiry = timezone.now() - timedelta(days=100)
        self.user.save()
        self.pay()
        self.assertAlmostEqual(self.ends_in(), MEMBERSHIP_PERIOD, delta=timedelta(minutes=1))

    def test_renewing_early_keeps_the_days_left(self):
        self.user.membership_expiry = timezone.now() + timedelta(days=10)
        self.user.save()
        self.pay()
        self.assertAlmostEqual(self.ends_in(), MEMBERSHIP_PERIOD + timedelta(days=10), delta=timedelta(minutes=1))

    def test_a_repeated_result_extends_once(self):
        Payment.objects.create(student=self.user, amount=200, phone_number="254712345678", external_reference="x")
        self.pay()
        self.pay()
        self.assertAlmostEqual(self.ends_in(), MEMBERSHIP_PERIOD, delta=timedelta(minutes=1))
        self.assertEqual(Payment.objects.filter(status="completed").count(), 1)

    def test_result_that_arrives_before_the_checkout_id(self):
        Payment.objects.update(checkout_request_id=None)
        self.pay()
        self.assertEqual(self.payment()["status"], "completed")

    def test_a_result_for_another_checkout_does_not_pay_for_this_one(self):
        self.callback(0, items=[("MpesaReceiptNumber", "OTHER"), ("PhoneNumber", 254712345678)], checkout="ws_other")
        self.assertEqual(self.payment()["status"], "pending")

    def test_paying_does_not_undo_points_earned_meanwhile(self):
        User.objects.filter(pk=self.user.pk).update(points=70)
        self.pay()
        self.user.refresh_from_db()
        self.assertEqual(self.user.points, 70)

    def test_phone_numbers(self):
        with mock.patch("apps.payments.views.initiate_stk_push", return_value={}) as push:
            for phone in ("0712345678", "+254 712 345 678", "712345678", "254712345678"):
                self.assertEqual(self.client.post("/api/pay/", {"phone": phone}, format="json").status_code, 500)
                self.assertEqual(push.call_args.args[0], "254712345678")
            for phone in ("", "12345", "0812345678", None):
                self.assertEqual(self.client.post("/api/pay/", {"phone": phone}, format="json").status_code, 400)


class PaidMemberAdminTests(TestCase):
    url = "/admin/payments/paidmember/"

    def setUp(self):
        self.client.force_login(User.objects.create(username="admin", is_staff=True, is_superuser=True))
        now = timezone.now()
        self.active = self.member("amina", now + timedelta(days=60), "RCPT1", paid_days_ago=60)
        self.lapsed = self.member("brian", now - timedelta(days=5), "RCPT2", paid_days_ago=125)
        # Lapsed 100 days ago, then renewed yesterday under the old fault: 21 days instead of 120
        self.short = self.member("cate", now + timedelta(days=20), "RCPT3", paid_days_ago=1)
        self.cash = User.objects.create(username="dan", membership_expiry=now + timedelta(days=10))
        never = User.objects.create(username="eve")
        Payment.objects.create(student=never, amount=200, phone_number="254711111111", external_reference="e")

    def member(self, name, expiry, receipt, paid_days_ago):
        user = User.objects.create(
            username=name, admission_number=f"ADM-{name}", phone_number=f"07{name}", membership_expiry=expiry
        )
        payment = Payment.objects.create(
            student=user,
            amount=200,
            phone_number="254712345678",
            external_reference=receipt,
            mpesa_receipt=receipt,
            status="completed",
        )
        Payment.objects.filter(pk=payment.pk).update(timestamp=timezone.now() - timedelta(days=paid_days_ago))
        return user

    def names(self, query=""):
        response = self.client.get(self.url + query)
        self.assertEqual(response.status_code, 200)
        return [m.username for m in response.context["cl"].result_list]

    def test_lists_only_people_who_paid(self):
        self.assertEqual(self.names(), ["amina", "brian", "cate", "dan"])

    def test_filters_and_search(self):
        self.assertEqual(self.names("?membership=active"), ["amina", "cate", "dan"])
        self.assertEqual(self.names("?membership=expired"), ["brian"])
        self.assertEqual(self.names("?membership=ending"), ["dan"])
        self.assertEqual(self.names("?membership=short"), ["cate"])
        self.assertEqual(self.names("?paid=30"), ["cate"])
        self.assertEqual(self.names("?paid=none"), ["dan"])
        self.assertEqual(self.names("?q=RCPT2"), ["brian"])
        self.assertEqual(self.names("?q=ADM-amina"), ["amina"])

    def test_member_page_is_read_only(self):
        page = self.client.get(f"{self.url}{self.active.pk}/change/")
        self.assertContains(page, "RCPT1")
        self.assertNotContains(page, 'name="_save"')
        self.assertEqual(self.client.post(f"{self.url}{self.active.pk}/change/", {}).status_code, 403)

    def test_download_follows_the_filters(self):
        response = self.client.post(
            self.url + "export/?membership=expired",
            {"format": "0", "resource": "", **self.export_fields()},
        )
        rows = response.content.decode().splitlines()
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("RCPT2", rows[1])
        self.assertIn("Expired", rows[1])
        self.assertNotIn("password", rows[0])

    def export_fields(self):
        form = self.client.get(self.url + "export/").context["form"]
        return {name: "on" for name in form.fields if name.startswith("paidmemberresource_")}

    def test_giving_the_time_paid_for(self):
        everyone = [self.active.pk, self.lapsed.pk, self.short.pk, self.cash.pk]
        self.client.post(self.url, {"action": "give_paid_time", "_selected_action": everyone})
        expected = timezone.now() - timedelta(days=1) + MEMBERSHIP_PERIOD
        self.short.refresh_from_db()
        self.assertAlmostEqual(self.short.membership_expiry, expected, delta=timedelta(minutes=1))
        before = self.active.membership_expiry
        self.active.refresh_from_db()
        self.assertEqual(self.active.membership_expiry, before)
        self.assertEqual(PaidMember.objects.get(pk=self.short.pk).ends_too_early, False)

    def test_staff_can_record_a_payment_by_hand(self):
        payment = Payment.objects.get(external_reference="e")
        self.client.post(
            f"/admin/payments/payment/{payment.pk}/change/",
            {
                "student": payment.student_id,
                "amount": "200",
                "phone_number": payment.phone_number,
                "external_reference": "e",
                "status": "completed",
            },
        )
        self.assertTrue(User.objects.get(username="eve").is_active_member)
        self.assertIn("eve", self.names())

    def test_students_cannot_open_it(self):
        self.client.force_login(self.active)
        self.assertEqual(self.client.get(self.url).status_code, 302)
