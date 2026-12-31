from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from materials.models import Material
from .models import Collection, PickupRequest, SellerPayment


User = get_user_model()


class SellerPaymentPortalTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email="payment-portal-seller@example.com",
            name="Payment Seller",
            password="StrongPassword!123",
            phone="9876543111",
            role="SELLER",
        )
        self.other_seller = User.objects.create_user(
            email="payment-portal-other@example.com",
            name="Other Seller",
            password="StrongPassword!123",
            phone="9876543112",
            role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="payment-portal-driver@example.com",
            name="Payment Driver",
            password="StrongPassword!123",
            phone="9876543113",
            role="DRIVER",
        )
        self.material = Material.objects.create(material_name="Payment Portal Material")
        self.own_pickup, self.own_collection = self.make_pickup_and_collection(
            self.seller, 1
        )
        self.client.force_login(self.seller)

    def make_pickup_and_collection(self, seller, suffix):
        pickup = PickupRequest.objects.create(
            seller=seller,
            material=self.material,
            estimated_weight="8.000",
            waste_photo=f"pickup_photos/payment-{suffix}.jpg",
            pickup_address=f"Address {suffix}",
            preferred_date=date.today(),
            assigned_driver=self.driver,
            request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup,
            driver=self.driver,
            collection_status="WAREHOUSE_PENDING",
            seller_offer_status="ACCEPTED",
            total_amount="125.50",
        )
        return pickup, collection

    def test_payment_history_is_seller_scoped_by_payment_and_pickup_owner(self):
        own_payment = SellerPayment.objects.create(
            collection=self.own_collection,
            seller=self.seller,
            amount="125.50",
            payment_method="UPI",
            transaction_reference="own-reference-451",
            payment_status="PAID",
        )
        foreign_pickup, foreign_collection = self.make_pickup_and_collection(
            self.other_seller, 2
        )
        SellerPayment.objects.create(
            collection=foreign_collection,
            seller=self.seller,
            amount="999.00",
            payment_method="UPI",
            transaction_reference="foreign-pickup-reference",
        )
        _, mismatched_collection = self.make_pickup_and_collection(self.seller, 4)
        mismatched_payment = SellerPayment.objects.create(
            collection=mismatched_collection,
            seller=self.other_seller,
            amount="888.00",
            payment_method="CASH",
            transaction_reference="wrong-payment-owner",
        )
        response = self.client.get(reverse("seller-payment-history"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["page_obj"].object_list), [own_payment])
        self.assertContains(response, "own-reference-451")
        self.assertNotContains(response, "foreign-pickup-reference")
        self.assertNotContains(response, "wrong-payment-owner")
        self.assertNotContains(response, "999.00")
        self.assertNotIn(foreign_pickup.pk, [
            payment.collection.request_id
            for payment in response.context["page_obj"].object_list
        ])
        self.assertNotEqual(own_payment.pk, mismatched_payment.pk)

    def test_payment_status_filter_and_verification_information_render(self):
        SellerPayment.objects.create(
            collection=self.own_collection,
            seller=self.seller,
            amount="125.50",
            payment_method="UPI",
            transaction_reference="pending-reference",
            payment_status="PENDING_SELLER_CONFIRMATION",
        )
        failed_pickup, failed_collection = self.make_pickup_and_collection(
            self.seller, 3
        )
        SellerPayment.objects.create(
            collection=failed_collection,
            seller=self.seller,
            amount="90.00",
            payment_method="CASH",
            payment_status="FAILED",
        )
        response = self.client.get(
            reverse("seller-payment-history"),
            {"status": "PENDING_SELLER_CONFIRMATION"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertContains(response, "Awaiting Your Confirmation")
        self.assertNotContains(response, "90.00")
        self.assertNotEqual(failed_pickup.pk, self.own_pickup.pk)

    def test_payment_history_is_paginated_and_preserves_status_filter(self):
        for suffix in range(10, 21):
            _, collection = self.make_pickup_and_collection(self.seller, suffix)
            SellerPayment.objects.create(
                collection=collection,
                seller=self.seller,
                amount="125.50",
                payment_method="CASH",
                payment_status="PENDING_SELLER_CONFIRMATION",
            )

        first_page = self.client.get(
            reverse("seller-payment-history"),
            {"status": "PENDING_SELLER_CONFIRMATION"},
        )
        self.assertEqual(first_page.context["page_obj"].paginator.count, 11)
        self.assertEqual(len(first_page.context["page_obj"].object_list), 10)
        self.assertContains(first_page, "status=PENDING_SELLER_CONFIRMATION&amp;page=2")

        second_page = self.client.get(
            reverse("seller-payment-history"),
            {"status": "PENDING_SELLER_CONFIRMATION", "page": "2"},
        )
        self.assertEqual(second_page.context["page_obj"].number, 2)
        self.assertEqual(len(second_page.context["page_obj"].object_list), 1)

    def test_detail_hides_payment_owned_by_another_seller(self):
        SellerPayment.objects.create(
            collection=self.own_collection,
            seller=self.other_seller,
            amount="125.50",
            payment_method="UPI",
            transaction_reference="private-other-seller-reference",
        )
        response = self.client.get(
            reverse("seller_pickup_detail", args=[self.own_pickup.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["seller_payment"])
        self.assertNotContains(response, "private-other-seller-reference")
        self.assertContains(response, "Warehouse verification")
        self.assertContains(response, "Pending Verification")

    def test_payment_history_requires_seller_authentication(self):
        self.client.logout()
        response = self.client.get(reverse("seller-payment-history"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

        self.client.force_login(self.other_seller)
        self.assertEqual(self.client.get(reverse("seller-payment-history")).status_code, 200)

        buyer = User.objects.create_user(
            email="payment-portal-buyer@example.com",
            name="Payment Buyer",
            password="StrongPassword!123",
            phone="9876543114",
            role="BUYER_ADMIN",
        )
        self.client.force_login(buyer)
        self.assertEqual(self.client.get(reverse("seller-payment-history")).status_code, 403)

    def test_dashboard_statistics_match_pickup_status_buckets(self):
        for suffix, status in (
            (5, "PENDING"),
            (6, "ASSIGNED"),
            (7, "IN_PROGRESS"),
            (8, "CANCELLED"),
        ):
            PickupRequest.objects.create(
                seller=self.seller,
                material=self.material,
                estimated_weight="2.000",
                waste_photo=f"pickup_photos/dashboard-{suffix}.jpg",
                pickup_address=f"Dashboard address {suffix}",
                preferred_date=date.today(),
                request_status=status,
            )

        response = self.client.get(reverse("seller-dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_requests"], 5)
        self.assertEqual(response.context["pending_requests"], 1)
        self.assertEqual(response.context["active_requests"], 2)
        self.assertEqual(response.context["completed_requests"], 1)

    def test_dashboard_payment_totals_use_seller_confirmation_status(self):
        SellerPayment.objects.create(
            collection=self.own_collection,
            seller=self.seller,
            amount="125.50",
            payment_method="CASH",
            payment_status="PENDING_SELLER_CONFIRMATION",
        )
        _, disputed_collection = self.make_pickup_and_collection(self.seller, 30)
        SellerPayment.objects.create(
            collection=disputed_collection,
            seller=self.seller,
            amount="50.00",
            payment_method="UPI",
            payment_status="DISPUTED",
        )

        response = self.client.get(reverse("seller-dashboard"))
        self.assertEqual(response.context["payments_awaiting_confirmation"], 1)
        self.assertEqual(response.context["awaiting_payment_amount"], Decimal("125.50"))
        self.assertEqual(response.context["disputed_payment_count"], 1)
