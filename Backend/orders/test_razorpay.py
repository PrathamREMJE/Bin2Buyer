import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from materials.models import Material, MaterialRate
from organizations.models import BuyerOrganization

from .forms import BuyerPaymentSubmissionForm
from .models import BuyerOrder, BuyerPayment, Delivery, RazorpayWebhookEvent
from .razorpay import (
    RZP_DUPLICATE,
    RZP_READY,
    amount_to_paise,
    create_razorpay_order,
    fetch_captured_payment_for_order,
    razorpay_is_configured,
    razorpay_webhook_is_configured,
    verify_webhook_signature,
)


class RazorpayAmountAndConfigurationTests(TransactionTestCase):
    def test_decimal_amount_conversion_rejects_invalid_values(self):
        self.assertEqual(amount_to_paise("123.45"), 12345)
        self.assertEqual(amount_to_paise("0.01"), 1)
        for value in ("0", "-1.00", "1.001", "NaN", "Infinity", "not-money"):
            with self.subTest(value=value):
                self.assertIsNone(amount_to_paise(value))

    @override_settings(
        RAZORPAY_TEST_MODE=True,
        RAZORPAY_KEY_ID="rzp_test_public_id",
        RAZORPAY_KEY_SECRET="configured",
    )
    def test_webhook_signature_is_checked_without_exposing_secret(self):
        body = b'{"event":"payment.failed"}'
        secret = "test-webhook-secret"
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        with override_settings(RAZORPAY_WEBHOOK_SECRET=secret):
            self.assertTrue(verify_webhook_signature(body, signature))
            self.assertFalse(verify_webhook_signature(body, "0" * 64))

    def test_order_paid_lookup_does_not_accept_an_uncaptured_payment(self):
        gateway = Mock()
        gateway.order.payments.return_value = {"items": [{
            "id": "pay_test_authorized", "order_id": "order_test", "status": "authorized", "captured": False,
        }]}
        with patch("orders.razorpay._client", return_value=gateway):
            self.assertIsNone(fetch_captured_payment_for_order("order_test"))

    @override_settings(
        RAZORPAY_TEST_MODE=True,
        RAZORPAY_KEY_ID="rzp_test_public_id",
        RAZORPAY_KEY_SECRET="configured",
        RAZORPAY_WEBHOOK_SECRET="",
    )
    def test_checkout_api_and_webhook_configuration_are_independent(self):
        self.assertTrue(razorpay_is_configured())
        self.assertFalse(razorpay_webhook_is_configured())

    def test_existing_manual_payment_methods_remain_supported_by_backend(self):
        self.assertEqual(
            [value for value, _label in BuyerPaymentSubmissionForm().fields["payment_method"].choices],
            ["CASH", "UPI", "BANK"],
        )


class RazorpayCheckoutPostgreSQLTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.organization = BuyerOrganization.objects.create(
            company_name="Razorpay Buyer", company_email="razorpay-buyer@example.com",
            company_phone="9876508801", company_address="Pune", business_type="Recycler", status="ACTIVE",
        )
        self.other_organization = BuyerOrganization.objects.create(
            company_name="Other Razorpay Buyer", company_email="other-rzp@example.com",
            company_phone="9876508802", company_address="Mumbai", business_type="Recycler", status="ACTIVE",
        )
        User = get_user_model()
        self.buyer = User.objects.create_user(
            email="razorpay-buyer@example.com", name="Buyer", password="StrongPassword!123",
            phone="9876508803", role="BUYER_MANAGER", organization=self.organization,
        )
        self.other_buyer = User.objects.create_user(
            email="other-razorpay-buyer@example.com", name="Other Buyer", password="StrongPassword!123",
            phone="9876508804", role="BUYER_MANAGER", organization=self.other_organization,
        )
        self.driver = User.objects.create_user(
            email="razorpay-driver@example.com", name="Driver", password="StrongPassword!123",
            phone="9876508805", role="DRIVER",
        )
        material = Material.objects.create(material_name="Razorpay Cardboard")
        rate = MaterialRate.objects.create(
            material=material, quality_grade="A", quality_criteria="Clean",
            purchase_rate="10.00", selling_rate="20.00", status="ACTIVE",
        )
        self.order = BuyerOrder.objects.create(
            organization=self.organization, requested_by=self.buyer, rate=rate,
            requested_quantity="2.000", approved_quantity="2.000", selling_rate="20.00",
            total_amount="40.00", delivery_address="Confirmed delivery",
            order_status="DELIVERED", assigned_driver=self.driver,
        )
        self.delivery = Delivery.objects.create(
            order=self.order, driver=self.driver, delivered_quantity="2.000",
            delivery_status="DELIVERED", buyer_confirmation="ACCEPTED",
        )
        self.gateway_settings = override_settings(
            RAZORPAY_TEST_MODE=True,
            RAZORPAY_KEY_ID="rzp_test_public_id",
            RAZORPAY_KEY_SECRET="test-api-secret",
            RAZORPAY_WEBHOOK_SECRET="test-webhook-secret",
        )
        self.gateway_settings.enable()
        self.addCleanup(self.gateway_settings.disable)

    def _remote_order(self, client, amount, receipt, order_id, payment_id):
        return {"id": "order_test_confirmed", "amount": amount, "currency": "INR"}

    @override_settings(RAZORPAY_WEBHOOK_SECRET="")
    def test_payment_page_shows_only_razorpay_without_webhook_secret(self):
        client = Client()
        client.force_login(self.buyer)
        response = client.get(reverse("buyer-order-payment", args=(self.order.pk,)))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pay Now")
        self.assertContains(response, "checkout.razorpay.com/v1/checkout.js")
        self.assertNotContains(response, "Cash to driver")
        self.assertNotContains(response, "UPI")
        self.assertNotContains(response, "Bank Transfer")
        self.assertNotContains(response, "Other supported payment methods")

    def test_order_history_card_aligns_status_details_and_payment_actions(self):
        client = Client()
        client.force_login(self.buyer)
        response = client.get(reverse("buyer-order-list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"Order #{self.order.pk}")
        self.assertContains(response, "Razorpay Cardboard")
        self.assertContains(response, "Order information")
        self.assertContains(response, "Pricing information")
        self.assertContains(response, "Status")
        self.assertContains(response, "Quantity")
        self.assertContains(response, "Total amount")
        self.assertContains(response, "Delivery")
        self.assertContains(response, "Payment")
        self.assertContains(response, "View details")
        self.assertContains(response, "Track order")
        self.assertContains(response, "Pay Now")

    def test_order_history_does_not_offer_new_checkout_over_pending_manual_payment(self):
        payment = BuyerPayment.objects.create(
            order=self.order, organization=self.organization, paid_by=self.buyer,
            collected_by=self.driver, amount="40.00", payment_method="BANK", payment_status="PENDING",
        )
        client = Client()
        client.force_login(self.buyer)
        manual_response = client.get(reverse("buyer-order-list"))
        self.assertContains(manual_response, "Payment status")
        self.assertNotContains(manual_response, "Pay Now")
        payment.payment_method = "RAZORPAY"
        payment.save(update_fields=("payment_method",))
        razorpay_response = client.get(reverse("buyer-order-list"))
        self.assertContains(razorpay_response, "Pay Now")

    def test_checkout_uses_confirmed_server_amount_and_reuses_concurrent_start(self):
        if connection.vendor != "postgresql":
            self.skipTest("Concurrent Razorpay order creation requires PostgreSQL row locks.")
        barrier = Barrier(2)

        def begin_checkout():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return create_razorpay_order(self.order.pk, self.buyer.pk)
            finally:
                close_old_connections()

        with patch("orders.razorpay._remote_order_create", side_effect=self._remote_order) as remote_create:
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = [future.result(timeout=30) for future in (
                    executor.submit(begin_checkout), executor.submit(begin_checkout),
                )]
        self.assertTrue(all(result.outcome == RZP_READY for result in results))
        self.assertEqual(len({result.payment_id for result in results}), 1)
        self.assertEqual(len({result.gateway_order_id for result in results}), 1)
        self.assertEqual(results[0].amount_paise, 4000)
        self.assertEqual(remote_create.call_count, 1)
        self.assertEqual(BuyerPayment.objects.filter(order=self.order, payment_method="RAZORPAY").count(), 1)

    def test_unconfirmed_delivery_and_other_buyer_cannot_create_checkout(self):
        self.delivery.buyer_confirmation = "PENDING"
        self.delivery.save(update_fields=("buyer_confirmation",))
        self.assertNotEqual(create_razorpay_order(self.order.pk, self.buyer.pk).outcome, RZP_READY)
        self.delivery.buyer_confirmation = "ACCEPTED"
        self.delivery.save(update_fields=("buyer_confirmation",))
        self.assertNotEqual(create_razorpay_order(self.order.pk, self.other_buyer.pk).outcome, RZP_READY)
        self.assertFalse(BuyerPayment.objects.filter(order=self.order).exists())

    def test_duplicate_webhook_is_idempotent_and_failed_event_does_not_pay(self):
        payment = BuyerPayment.objects.create(
            order=self.order, organization=self.organization, paid_by=self.buyer,
            collected_by=self.driver, amount="40.00", payment_method="RAZORPAY",
            payment_status="PENDING", razorpay_order_id="order_test_confirmed", currency="INR",
        )
        body = json.dumps({
            "event": "payment.failed",
            "payload": {"payment": {"entity": {
                "id": "pay_test_failed", "order_id": "order_test_confirmed",
                "amount": 4000, "currency": "INR", "status": "failed",
            }}},
        }).encode()
        signature = hmac.new(b"test-webhook-secret", body, hashlib.sha256).hexdigest()
        client = Client()
        url = reverse("razorpay-webhook")
        headers = {
            "HTTP_X_RAZORPAY_SIGNATURE": signature,
            "HTTP_X_RAZORPAY_EVENT_ID": "evt_test_failed_once",
        }
        first = client.generic("POST", url, body, content_type="application/json", **headers)
        second = client.generic("POST", url, body, content_type="application/json", **headers)
        payment.refresh_from_db()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(payment.payment_status, "FAILED")
        self.assertTrue(payment.signature_verified)
        self.assertEqual(RazorpayWebhookEvent.objects.filter(event_id="evt_test_failed_once").count(), 1)
        self.assertEqual(BuyerPayment.objects.filter(order=self.order, payment_status="PAID").count(), 0)

    def test_checkout_callback_with_invalid_signature_never_marks_paid(self):
        payment = BuyerPayment.objects.create(
            order=self.order, organization=self.organization, paid_by=self.buyer,
            amount="40.00", payment_method="RAZORPAY", payment_status="PENDING",
            razorpay_order_id="order_test_confirmed", currency="INR",
        )
        utility = Mock()
        utility.verify_payment_signature.side_effect = ValueError("invalid signature")
        client = Mock(utility=utility, payment=Mock())
        with patch("orders.razorpay._client", return_value=client):
            response = Client()
            response.force_login(self.buyer)
            result = response.post(reverse(
                "buyer-razorpay-verify", args=(self.order.pk, payment.pk),
            ), {
                "razorpay_order_id": "order_test_confirmed",
                "razorpay_payment_id": "pay_test_uncaptured",
                "razorpay_signature": "not-valid",
            })
        payment.refresh_from_db()
        self.assertEqual(result.status_code, 400)
        self.assertEqual(payment.payment_status, "PENDING")
        self.assertFalse(payment.signature_verified)
        client.payment.fetch.assert_not_called()

