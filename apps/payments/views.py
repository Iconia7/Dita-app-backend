import logging
import os
import re
import uuid
from datetime import timedelta

import hmac
from django.db import transaction
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.users.models import User

from .models import Payment
from .serializers import PaymentSerializer
from .utils import initiate_stk_push

logger = logging.getLogger(__name__)


def kenyan_mobile(phone):
    """The number as M-Pesa wants it (2547XXXXXXXX), or None if it is not a Kenyan mobile number."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if digits.startswith("0"):
        digits = "254" + digits[1:]
    elif len(digits) == 9:
        digits = "254" + digits
    return digits if re.fullmatch(r"254[17]\d{8}", digits) else None


class PaymentViewSet(viewsets.ReadOnlyModelViewSet):
    """
    ViewSet for managing payments, allowing authenticated users to view their payment history and details.
    """

    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Payment.objects.filter(student=self.request.user).order_by("-timestamp", "-id")


class InitiatePaymentView(APIView):
    """
    APIView for initiating an M-Pesa STK push.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        phone_number = request.data.get("phone")
        user_id = request.user.id  # Force the user ID to be the authenticated user
        amount = 200

        phone_number = kenyan_mobile(phone_number)
        if not phone_number:
            return Response(
                {"error": "Enter a Safaricom number like 0712345678."}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            student_user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({"error": "Student not found."}, status=status.HTTP_404_NOT_FOUND)

        external_reference = f"dita-pay-{student_user.id}-{uuid.uuid4().hex[:12]}"

        try:
            payment = Payment.objects.create(
                student=student_user,
                phone_number=phone_number,
                amount=amount,
                external_reference=external_reference,
                status="pending",
            )
        except Exception as e:
            logger.error(f"Error creating payment record: {e}")
            return Response(
                {"error": "We couldn't start the payment. Try again."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        response = initiate_stk_push(phone_number, amount, external_reference)
        if not response:
            return Response({"error": "Failed to initiate M-Pesa STK push."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        # Store Safaricom IDs for reliable callback matching
        payment.checkout_request_id = response.get("CheckoutRequestID")
        payment.merchant_request_id = response.get("MerchantRequestID")
        # Only these: the result may already have come in and marked the payment completed
        payment.save(update_fields=["checkout_request_id", "merchant_request_id"])

        return Response(
            {"message": "STK push sent. Enter PIN.", "payment_id": payment.id}, status=status.HTTP_200_OK
        )


class MpesaCallbackView(APIView):
    """
    APIView for handling Safaricom M-Pesa callbacks.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    # Safaricom sends every result from the same few addresses. Turning one away would lose a payment.
    throttle_classes = []

    def find_payment(self, checkout_request_id, phone):
        """The payment a successful result is for."""
        payments = Payment.objects.select_for_update()
        if checkout_request_id:
            payment = payments.filter(checkout_request_id=checkout_request_id).first()
            if payment:
                return payment
        # The result can overtake the reply that carries the checkout id, or that reply can be lost
        if phone:
            return (
                payments.filter(
                    phone_number=str(phone),
                    status="pending",
                    checkout_request_id__isnull=True,
                    timestamp__gte=timezone.now() - timedelta(days=1),
                )
                .order_by("-timestamp", "-id")
                .first()
            )
        return None

    def post(self, request, *args, **kwargs):
        # Validate Secret Token
        token = request.query_params.get("token")
        expected_token = os.getenv("MPESA_CALLBACK_SECRET")
        
        if not expected_token or not token or not hmac.compare_digest(token, expected_token):
            logger.error("UNAUTHORIZED: Callback attempt with an invalid token")
            return Response({"ResultCode": 1, "ResultDesc": "Unauthorized"}, status=status.HTTP_401_UNAUTHORIZED)

        data = request.data.get("Body", {}).get("stkCallback", {})
        code = data.get("ResultCode")
        meta = data.get("CallbackMetadata", {}).get("Item", [])
        receipt, phone = None, None

        for item in meta:
            if item.get("Name") == "MpesaReceiptNumber":
                receipt = item.get("Value")
            if item.get("Name") == "PhoneNumber":
                phone = item.get("Value")

        checkout_request_id = data.get("CheckoutRequestID")

        if code == 0:
            with transaction.atomic():
                if receipt and Payment.objects.filter(mpesa_receipt=receipt).exists():
                    logger.info(f"Receipt {receipt} was already recorded")
                else:
                    payment = self.find_payment(checkout_request_id, phone)
                    if payment is None:
                        # Money arrived that no record explains, so staff need enough to trace it
                        logger.error(f"No payment matches receipt {receipt}, checkout {checkout_request_id}")
                    elif payment.complete(receipt):
                        logger.info(f"SUCCESS: Membership extended for {payment.student.username}")
        else:
            logger.warning(f"FAILED: M-Pesa payment failed with code {code}")
            if code is not None and checkout_request_id:
                Payment.objects.filter(checkout_request_id=checkout_request_id, status="pending").update(
                    status="failed",
                    result_code=str(code)[:20],
                    result_description=str(data.get("ResultDesc") or "")[:255],
                )

        return Response({"ResultCode": 0, "ResultDesc": "Accepted"}, status=status.HTTP_200_OK)
