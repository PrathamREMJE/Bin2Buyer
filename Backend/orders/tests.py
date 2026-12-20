from datetime import date
from decimal import Decimal
from threading import Barrier
from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from inventory.models import Inventory
from materials.models import Material, MaterialRate
from organizations.models import BuyerOrganization
from waste_collection.models import Collection, PickupRequest

from .models import BuyerOrder
from .services import create_pending_order, validate_requested_quantity


User = get_user_model()


class BuyerPhase7ATests(TestCase):
    def setUp(self):
        self.organization = BuyerOrganization.objects.create(
            company_name="Phase7 Buyer",
            company_email="phase7@example.com",
            company_phone="9876501001",
            company_address="Pune",
            business_type="Recycler",
            status="ACTIVE",
        )
        self.other_organization = BuyerOrganization.objects.create(
            company_name="Other Buyer",
            company_email="other-phase7@example.com",
            company_phone="9876501002",
            company_address="Mumbai",
            business_type="Manufacturer",
            status="ACTIVE",
        )
        self.admin = User.objects.create_user(
            email="phase7-admin@example.com", name="Buyer Admin",
            password="StrongPassword!123", phone="9876501003",
            role="BUYER_ADMIN", organization=self.organization,
        )
        self.manager = User.objects.create_user(
            email="phase7-manager@example.com", name="Buyer Manager",
            password="StrongPassword!123", phone="9876501004",
            role="BUYER_MANAGER", organization=self.organization,
        )
        self.other_manager = User.objects.create_user(
            email="phase7-other-manager@example.com", name="Other Manager",
            password="StrongPassword!123", phone="9876501005",
            role="BUYER_MANAGER", organization=self.other_organization,
        )
        self.seller = User.objects.create_user(
            email="phase7-seller@example.com", name="Seller",
            password="StrongPassword!123", phone="9876501006",
            role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="phase7-driver@example.com", name="Driver",
            password="StrongPassword!123", phone="9876501007",
            role="DRIVER",
        )
        self.inactive_buyer = User.objects.create_user(
            email="phase7-inactive@example.com", name="Inactive Buyer",
            password="StrongPassword!123", phone="9876501008",
            role="BUYER_MANAGER", organization=self.organization, status="INACTIVE",
        )
        self.inactive_org = BuyerOrganization.objects.create(
            company_name="Inactive Buyer Org",
            company_email="inactive-buyer-org@example.com",
            company_phone="9876501009",
            company_address="Delhi",
            business_type="Recycler",
            status="INACTIVE",
        )
        self.inactive_org_manager = User.objects.create_user(
            email="phase7-inactive-org@example.com", name="Inactive Org Manager",
            password="StrongPassword!123", phone="9876501010",
            role="BUYER_MANAGER", organization=self.inactive_org,
        )

        self.material = Material.objects.create(
            material_name="Corrugated Paper",
            status="ACTIVE",
        )
        self.rate = MaterialRate.objects.create(
            material=self.material,
            quality_grade="A",
            quality_criteria="Clean and dry",
            purchase_rate="12.00",
            selling_rate="16.50",
            status="ACTIVE",
        )
        self.inventory = self.make_inventory(
            quantity="100.000",
            receipt="PHASE7-ELIGIBLE",
        )

    def make_inventory(self, *, quantity, receipt, rate=None, warehouse_status="VERIFIED",
                       collection_status="COMPLETED", offer_status="ACCEPTED"):
        rate = rate or self.rate
        pickup = PickupRequest.objects.create(
            seller=self.seller,
            material=rate.material,
            estimated_weight="100.000",
            waste_photo="pickup_photos/phase7.jpg",
            pickup_address="Phase7 warehouse",
            preferred_date=date.today(),
            assigned_driver=self.driver,
            request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup,
            driver=self.driver,
            rate=rate,
            actual_weight=quantity,
            quality_grade=rate.quality_grade,
            purchase_rate="12.00",
            total_amount="1200.00",
            seller_offer_status=offer_status,
            warehouse_verification_status=warehouse_status,
            collection_status=collection_status,
            collection_date=timezone.now(),
            receipt_number=receipt,
        )
        return Inventory.objects.create(
            collection=collection,
            rate=rate,
            available_quantity=quantity,
        )

    def test_catalogue_only_shows_eligible_stock_and_hides_sensitive_rates(self):
        client = Client()
        client.force_login(self.manager)
        response = client.get(reverse("buyer-catalogue"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Corrugated Paper")
        self.assertContains(response, "16.50")
        self.assertContains(response, "100.000")
        self.assertNotContains(response, "purchase_rate")
        self.assertNotContains(response, "12.00")
        self.assertNotContains(response, "phase7-seller")

        inactive_rate = MaterialRate.objects.create(
            material=self.material,
            quality_grade="B",
            quality_criteria="Average",
            purchase_rate="8.00",
            selling_rate="11.00",
            status="INACTIVE",
        )
        self.make_inventory(quantity="30.000", receipt="PHASE7-INACTIVE", rate=inactive_rate)
        zero = MaterialRate.objects.create(
            material=self.material,
            quality_grade="C",
            quality_criteria="Low",
            purchase_rate="5.00",
            selling_rate="7.00",
            status="ACTIVE",
        )
        self.make_inventory(quantity="0.000", receipt="PHASE7-ZERO", rate=zero)
        response = client.get(reverse("buyer-catalogue"))
        self.assertNotContains(response, "Grade B")
        self.assertNotContains(response, "Grade C")

    def test_order_creation_sets_trusted_values_and_accepts_pending_request(self):
        client = Client()
        client.force_login(self.manager)
        response = client.post(reverse("buyer-order-create"), {
            "rate": self.rate.rate_id,
            "requested_quantity": "25.500",
            "delivery_address": "Buyer warehouse, Pune",
            "instructions": "Deliver before noon",
            "organization": self.other_organization.organization_id,
            "requested_by": self.other_manager.user_id,
            "approved_quantity": "999",
            "selling_rate": "999",
            "total_amount": "999",
            "invoice_number": "FORGED",
            "assigned_driver": self.driver.user_id,
            "order_status": "DELIVERED",
        })
        order = BuyerOrder.objects.get(requested_by=self.manager)
        self.assertRedirects(response, reverse("buyer-order-detail", args=[order.order_id]))
        self.assertEqual(order.organization, self.organization)
        self.assertEqual(order.requested_by, self.manager)
        self.assertEqual(order.requested_quantity, 25.500)
        self.assertEqual(order.order_status, "PENDING")
        self.assertIsNone(order.approved_quantity)
        self.assertIsNone(order.selling_rate)
        self.assertIsNone(order.total_amount)
        self.assertIsNone(order.invoice_number)
        self.assertIsNone(order.assigned_driver)

    def test_buyer_admin_can_create_order(self):
        client = Client()
        client.force_login(self.admin)
        response = client.post(reverse("buyer-order-create"), {
            "rate": self.rate.rate_id,
            "requested_quantity": "12.000",
            "delivery_address": "Admin warehouse, Pune",
            "instructions": "",
        })
        self.assertEqual(response.status_code, 302)
        order = BuyerOrder.objects.get(requested_by=self.admin)
        self.assertEqual(order.organization, self.organization)
        self.assertEqual(order.order_status, "PENDING")

    def test_invalid_quantity_and_insufficient_stock_are_rejected(self):
        client = Client()
        client.force_login(self.manager)
        zero = client.post(reverse("buyer-order-create"), {
            "rate": self.rate.rate_id,
            "requested_quantity": "0",
            "delivery_address": "Pune",
        })
        self.assertEqual(zero.status_code, 200)
        self.assertContains(zero, "greater than zero")
        excess = client.post(reverse("buyer-order-create"), {
            "rate": self.rate.rate_id,
            "requested_quantity": "101",
            "delivery_address": "Pune",
        })
        self.assertEqual(excess.status_code, 200)
        self.assertContains(excess, "exceeds remaining orderable stock")
        self.assertFalse(BuyerOrder.objects.exists())

    def test_invalid_direct_service_quantity_inputs_are_rejected_safely(self):
        for invalid in (
            None,
            "",
            " ",
            "not-a-number",
            "NaN",
            "Infinity",
            "-Infinity",
            float("nan"),
            float("inf"),
            float("-inf"),
            True,
            0,
            -1,
            "0",
            "-0.001",
            "1.0001",
        ):
            with self.subTest(invalid=invalid):
                order, error = create_pending_order(
                    user=self.manager,
                    organization=self.organization,
                    rate=self.rate,
                    requested_quantity=invalid,
                    delivery_address="Pune",
                )
                self.assertIsNone(order)
                self.assertTrue(error)

    def test_pending_orders_reduce_remaining_stock_but_other_statuses_do_not(self):
        pending = BuyerOrder.objects.create(
            organization=self.other_organization,
            requested_by=self.other_manager,
            rate=self.rate,
            requested_quantity="60.000",
            delivery_address="Existing pending",
            order_status="PENDING",
        )

        non_pending_statuses = [
            status
            for status, _label in BuyerOrder.STATUS_CHOICES
            if status != "PENDING"
        ]

        for status in non_pending_statuses:
            non_pending = BuyerOrder.objects.create(
                organization=self.organization,
                requested_by=self.manager,
                rate=self.rate,
                requested_quantity="30.000",
                delivery_address=f"Existing {status}",
                order_status=status,
            )
            with self.subTest(status=status):
                order, error = create_pending_order(
                    user=self.manager,
                    organization=self.organization,
                    rate=self.rate,
                    requested_quantity="41.000",
                    delivery_address="Pune",
                )
                self.assertIsNone(order)
                self.assertIn("remaining orderable stock (40.000 kg)", error)

                order, error = create_pending_order(
                    user=self.manager,
                    organization=self.organization,
                    rate=self.rate,
                    requested_quantity="40.000",
                    delivery_address="Pune",
                )
                self.assertIsNotNone(order)
                self.assertIsNone(error)
                self.assertEqual(order.requested_quantity, Decimal("40.000"))

                BuyerOrder.objects.filter(
                    order_id=order.order_id
                ).delete()
            non_pending.delete()

        pending.refresh_from_db()
        self.assertEqual(pending.order_status, "PENDING")

    def test_order_list_and_detail_are_organization_isolated(self):
        own = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=self.manager,
            rate=self.rate,
            requested_quantity="10",
            delivery_address="Own address",
            order_status="PENDING",
        )
        foreign = BuyerOrder.objects.create(
            organization=self.other_organization,
            requested_by=self.other_manager,
            rate=self.rate,
            requested_quantity="10",
            delivery_address="Foreign address",
            order_status="PENDING",
        )
        client = Client()
        client.force_login(self.manager)
        list_response = client.get(reverse("buyer-order-list"))
        self.assertContains(list_response, f"#{own.order_id}")
        self.assertNotContains(list_response, f"#{foreign.order_id}")
        detail_response = client.get(reverse("buyer-order-detail", args=[own.order_id]))
        self.assertEqual(detail_response.status_code, 200)
        foreign_response = client.get(reverse("buyer-order-detail", args=[foreign.order_id]))
        self.assertEqual(foreign_response.status_code, 404)
        self.assertNotIn(b"Foreign address", foreign_response.content)

    def test_seller_driver_and_inactive_buyers_cannot_access_buyer_pages(self):
        client = Client()
        for user in (self.seller, self.driver, self.inactive_buyer, self.inactive_org_manager):
            client.force_login(user)
            for name in ("buyer-catalogue", "buyer-order-list", "buyer-order-create"):
                with self.subTest(user=user.email, route=name):
                    status_code = client.get(reverse(name)).status_code
                    if user.status == "INACTIVE":
                        self.assertIn(status_code, (403, 302))
                    else:
                        self.assertEqual(status_code, 403)

    def test_inactive_organization_cannot_access_buyer_dashboard(self):
        client = Client()
        client.force_login(self.inactive_org_manager)
        response = client.get(reverse("buyer-dashboard"))
        self.assertIn(response.status_code, (403, 404))


class PostgreSQLConcurrentPendingOrderTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("Real row-lock concurrency is tested only on PostgreSQL.")

        self.organization = BuyerOrganization.objects.create(
            company_name="Concurrent Buyer",
            company_email="concurrent@example.com",
            company_phone="9876502001",
            company_address="Pune",
            business_type="Recycler",
            status="ACTIVE",
        )
        self.other_organization = BuyerOrganization.objects.create(
            company_name="Concurrent Other Buyer",
            company_email="concurrent-other@example.com",
            company_phone="9876502002",
            company_address="Mumbai",
            business_type="Manufacturer",
            status="ACTIVE",
        )
        self.manager = User.objects.create_user(
            email="concurrent-manager@example.com", name="Concurrent Manager",
            password="StrongPassword!123", phone="9876502003",
            role="BUYER_MANAGER", organization=self.organization,
        )
        self.other_manager = User.objects.create_user(
            email="concurrent-other-manager@example.com", name="Concurrent Other Manager",
            password="StrongPassword!123", phone="9876502004",
            role="BUYER_MANAGER", organization=self.other_organization,
        )
        self.seller = User.objects.create_user(
            email="concurrent-seller@example.com", name="Concurrent Seller",
            password="StrongPassword!123", phone="9876502005",
            role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="concurrent-driver@example.com", name="Concurrent Driver",
            password="StrongPassword!123", phone="9876502006",
            role="DRIVER",
        )
        self.material = Material.objects.create(material_name="Concurrent Paper")
        self.rate = MaterialRate.objects.create(
            material=self.material,
            quality_grade="A",
            quality_criteria="Clean",
            purchase_rate="10.00",
            selling_rate="14.00",
            status="ACTIVE",
        )
        pickup = PickupRequest.objects.create(
            seller=self.seller,
            material=self.material,
            estimated_weight="10.000",
            waste_photo="pickup_photos/concurrent.jpg",
            pickup_address="Concurrent warehouse",
            preferred_date=date.today(),
            assigned_driver=self.driver,
            request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup,
            driver=self.driver,
            rate=self.rate,
            actual_weight="10.000",
            quality_grade="A",
            purchase_rate="10.00",
            total_amount="100.00",
            seller_offer_status="ACCEPTED",
            warehouse_verification_status="VERIFIED",
            collection_status="COMPLETED",
            collection_date=timezone.now(),
            receipt_number="CONCURRENT-PHASE7",
        )
        Inventory.objects.create(
            collection=collection,
            rate=self.rate,
            available_quantity="10.000",
        )

    def submit_order(self, barrier, user, organization, quantity):
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            return create_pending_order(
                user=user,
                organization=organization,
                rate=self.rate,
                requested_quantity=quantity,
                delivery_address="Concurrent buyer address",
            )
        finally:
            close_old_connections()

    def test_concurrent_same_rate_orders_are_serialized_on_postgresql(self):
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                self.submit_order,
                barrier,
                self.manager,
                self.organization,
                "6.000",
            )
            second = executor.submit(
                self.submit_order,
                barrier,
                self.other_manager,
                self.other_organization,
                "6.000",
            )
            results = [first.result(timeout=30), second.result(timeout=30)]

        successes = [result for result in results if result[0] is not None]
        failures = [result for result in results if result[0] is None]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIn("remaining orderable stock (4.000 kg)", failures[0][1])
        self.assertEqual(BuyerOrder.objects.filter(order_status="PENDING").count(), 1)
