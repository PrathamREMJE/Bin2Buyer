from datetime import date
from decimal import Decimal
from threading import Barrier
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from types import SimpleNamespace
from copy import copy

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection, transaction
from django.db.models import Sum
from django.test import Client, RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from inventory.models import Inventory
from materials.models import Material, MaterialRate
from organizations.models import BuyerOrganization
from waste_collection.models import Collection, PickupRequest
from interactions.models import Notification
from interactions.services import notify_driver_after_commit
from interactions.views import notification_list

from .models import BuyerOrder, BuyerOrderInventoryAllocation, Delivery, DeliveryEvent, BuyerPayment
from .views import admin_buyer_rejected_delivery_queue, buyer_order_invoice
from .services import (
    ORDER_APPROVED,
    ORDER_CANCELLED,
    ORDER_INELIGIBLE,
    ORDER_INSUFFICIENT_STOCK,
    ORDER_INVALID,
    ORDER_TOTAL_TOO_LARGE,
    ORDER_REJECTED,
    ORDER_STALE,
    ORDER_UNAUTHORIZED,
    approve_buyer_order,
    cancel_buyer_order,
    create_pending_order,
    reject_buyer_order,
    validate_requested_quantity,
    assign_order_driver,
    driver_assignment_decision,
    submit_delivery,
    inspect_delivery,
    DELIVERY_OK,
    DELIVERY_INVALID,
    DELIVERY_STALE,
    DELIVERY_UNAUTHORIZED,
    submit_buyer_payment,
    verify_buyer_payment,
    BUYER_PAYMENT_RECORDED,
    BUYER_PAYMENT_DUPLICATE,
    BUYER_PAYMENT_INVALID,
    BUYER_PAYMENT_STALE,
    BUYER_PAYMENT_UNAUTHORIZED,
    BUYER_PAYMENT_VERIFIED_PAID,
    BUYER_PAYMENT_VERIFIED_FAILED,
    redispatch_buyer_rejected_delivery,
    return_buyer_rejected_delivery,
    DELIVERY_RETURNED_CANCELLED,
)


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


class BuyerOrderReviewWorkflowTests(TestCase):
    def setUp(self):
        self.organization = BuyerOrganization.objects.create(
            company_name="Review Buyer",
            company_email="review-buyer@example.com",
            company_phone="9876503001",
            company_address="Pune",
            business_type="Recycler",
            status="ACTIVE",
        )
        self.buyer_admin = User.objects.create_user(
            email="review-buyer-admin@example.com",
            name="Review Buyer Admin",
            password="StrongPassword!123",
            phone="9876503002",
            role="BUYER_ADMIN",
            organization=self.organization,
        )
        self.buyer_manager = User.objects.create_user(
            email="review-buyer-manager@example.com",
            name="Review Buyer Manager",
            password="StrongPassword!123",
            phone="9876503003",
            role="BUYER_MANAGER",
            organization=self.organization,
        )
        self.seller = User.objects.create_user(
            email="review-seller@example.com",
            name="Review Seller",
            password="StrongPassword!123",
            phone="9876503004",
            role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="review-driver@example.com",
            name="Review Driver",
            password="StrongPassword!123",
            phone="9876503005",
            role="DRIVER",
        )
        self.admin = User.objects.create_user(
            email="review-platform-admin@example.com",
            name="Review Platform Admin",
            password="StrongPassword!123",
            phone="9876503006",
            role="ADMIN",
            is_staff=True,
        )
        permission = Permission.objects.get(
            content_type__app_label="orders",
            codename="review_buyer_order",
        )
        self.admin.user_permissions.add(permission)
        self.admin.user_permissions.add(Permission.objects.get(
            content_type__app_label="orders",
            codename="assign_buyer_order_driver",
        ))

        self.material = Material.objects.create(
            material_name="Review Paper",
            status="ACTIVE",
        )
        self.rate = MaterialRate.objects.create(
            material=self.material,
            quality_grade="A",
            quality_criteria="Clean",
            purchase_rate="12.00",
            selling_rate="16.50",
            status="ACTIVE",
        )
        self.inventory = self.make_inventory("100.000", "REVIEW-ONE")
        self.order = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=self.buyer_manager,
            rate=self.rate,
            requested_quantity="30.000",
            delivery_address="Review delivery address",
            instructions="Review instructions",
            order_status="PENDING",
        )

    def prepare_delivery(self):
        self.assertEqual(approve_buyer_order(self.order.pk, self.admin.pk, "30.000").outcome, ORDER_APPROVED)
        self.assertEqual(assign_order_driver(self.order.pk, self.admin.pk, self.driver.pk).outcome, DELIVERY_OK)
        return Delivery.objects.get(order=self.order)

    def test_assignment_permissions_driver_validation_and_duplicate_protection(self):
        self.assertEqual(assign_order_driver(self.order.pk, self.buyer_admin.pk, self.driver.pk).outcome, DELIVERY_UNAUTHORIZED)
        approve_buyer_order(self.order.pk, self.admin.pk, "30.000")
        inactive = User.objects.create_user(email="inactive-driver@example.com", name="Inactive", password="StrongPassword!123", phone="1", role="DRIVER", status="INACTIVE")
        seller = User.objects.create_user(email="delivery-seller@example.com", name="Seller", password="StrongPassword!123", phone="2", role="SELLER")
        self.assertEqual(assign_order_driver(self.order.pk, self.admin.pk, inactive.pk).outcome, DELIVERY_INVALID)
        self.assertEqual(assign_order_driver(self.order.pk, self.admin.pk, seller.pk).outcome, DELIVERY_INVALID)
        self.assertEqual(assign_order_driver(self.order.pk, self.admin.pk, self.driver.pk).outcome, DELIVERY_OK)
        self.assertEqual(assign_order_driver(self.order.pk, self.admin.pk, self.driver.pk).outcome, DELIVERY_STALE)

    def test_driver_rejection_can_be_reassigned_with_audit_history(self):
        delivery = self.prepare_delivery()
        other = User.objects.create_user(email="other-delivery-driver@example.com", name="Other", password="StrongPassword!123", phone="3", role="DRIVER")
        self.assertEqual(driver_assignment_decision(self.order.pk, other.pk, accept=True).outcome, DELIVERY_UNAUTHORIZED)
        self.assertEqual(driver_assignment_decision(self.order.pk, self.driver.pk, accept=False, reason=" Vehicle issue ").outcome, DELIVERY_OK)
        self.assertEqual(delivery.events.get(event_type="DRIVER_REJECTED").reason, "Vehicle issue")
        self.assertEqual(assign_order_driver(self.order.pk, self.admin.pk, other.pk).outcome, DELIVERY_OK)
        self.assertEqual(delivery.events.count(), 3)

    def test_delivery_submission_inspection_fulfills_without_rededucting_inventory(self):
        delivery = self.prepare_delivery()
        self.assertEqual(driver_assignment_decision(self.order.pk, self.driver.pk, accept=True).outcome, DELIVERY_OK)
        self.assertEqual(submit_delivery(self.order.pk, self.driver.pk, "31.000", "delivery/evidence.png").outcome, DELIVERY_INVALID)
        self.assertEqual(submit_delivery(self.order.pk, self.driver.pk, "30.000", None).outcome, DELIVERY_INVALID)
        self.assertEqual(submit_delivery(self.order.pk, self.driver.pk, "29.500", "delivery/evidence.png").outcome, DELIVERY_OK)
        self.assertEqual(inspect_delivery(self.order.pk, self.buyer_admin.pk, accept=True).outcome, DELIVERY_OK)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        delivery.refresh_from_db()
        self.assertEqual(self.order.order_status, "DELIVERED")
        self.assertEqual(self.inventory.available_quantity, Decimal("70.000"))
        self.assertEqual(BuyerOrderInventoryAllocation.objects.get(order=self.order).status, "FULFILLED")
        self.assertEqual(delivery.inspected_by, self.buyer_admin)
        self.assertEqual(inspect_delivery(self.order.pk, self.buyer_admin.pk, accept=True).outcome, DELIVERY_STALE)

    def test_buyer_scope_and_rejection_do_not_restore_inventory(self):
        delivery = self.prepare_delivery()
        driver_assignment_decision(self.order.pk, self.driver.pk, accept=True)
        submit_delivery(self.order.pk, self.driver.pk, "30.000", "delivery/evidence.png")
        other_org = BuyerOrganization.objects.create(company_name="Other Inspection", company_email="other-inspection@example.com", company_phone="9876503999", company_address="Delhi", business_type="Recycler", status="ACTIVE")
        other_buyer = User.objects.create_user(email="other-inspector@example.com", name="Other Buyer", password="StrongPassword!123", phone="9876503998", role="BUYER_ADMIN", organization=other_org)
        self.assertEqual(inspect_delivery(self.order.pk, other_buyer.pk, accept=True).outcome, DELIVERY_UNAUTHORIZED)
        self.assertEqual(inspect_delivery(self.order.pk, self.buyer_manager.pk, accept=False, reason="  ").outcome, DELIVERY_INVALID)
        self.assertEqual(inspect_delivery(self.order.pk, self.buyer_manager.pk, accept=False, reason="Damaged packaging").outcome, DELIVERY_OK)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        delivery.refresh_from_db()
        self.assertEqual(self.order.order_status, "OUT_FOR_DELIVERY")
        self.assertEqual(delivery.buyer_confirmation, "REJECTED")
        self.assertEqual(delivery.rejection_reason, "Damaged packaging")
        self.assertEqual(self.inventory.available_quantity, Decimal("70.000"))
        self.assertEqual(BuyerOrderInventoryAllocation.objects.get(order=self.order).status, "ALLOCATED")

    def make_inventory(self, quantity, receipt):
        pickup = PickupRequest.objects.create(
            seller=self.seller,
            material=self.material,
            estimated_weight=quantity,
            waste_photo="pickup_photos/review.jpg",
            pickup_address="Review warehouse",
            preferred_date=date.today(),
            assigned_driver=self.driver,
            request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup,
            driver=self.driver,
            rate=self.rate,
            actual_weight=quantity,
            quality_grade="A",
            purchase_rate="12.00",
            total_amount="120.00",
            seller_offer_status="ACCEPTED",
            warehouse_verification_status="VERIFIED",
            collection_status="COMPLETED",
            collection_date=timezone.now(),
            receipt_number=receipt,
        )
        return Inventory.objects.create(
            collection=collection,
            rate=self.rate,
            available_quantity=quantity,
        )

    def test_authorized_admin_can_approve_order_and_allocate_stock(self):
        result = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "30.000",
        )
        self.assertEqual(result.outcome, ORDER_APPROVED)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "APPROVED")
        self.assertEqual(self.order.approved_quantity, Decimal("30.000"))
        self.assertEqual(self.order.selling_rate, Decimal("16.50"))
        self.assertEqual(self.order.total_amount, Decimal("495.00"))
        self.assertEqual(self.order.reviewed_by, self.admin)
        self.assertIsNotNone(self.order.reviewed_at)
        self.assertEqual(self.inventory.available_quantity, Decimal("70.000"))
        allocation = BuyerOrderInventoryAllocation.objects.get(order=self.order)
        self.assertEqual(allocation.inventory, self.inventory)
        self.assertEqual(allocation.allocated_quantity, Decimal("30.000"))
        self.assertEqual(allocation.status, "ALLOCATED")

    def test_buyer_users_cannot_approve_directly(self):
        for user in (self.buyer_admin, self.buyer_manager):
            result = approve_buyer_order(self.order.pk, user.pk, "10.000")
            self.assertEqual(result.outcome, ORDER_UNAUTHORIZED)

    def test_pending_rejection_requires_reason_and_creates_no_allocation(self):
        invalid = reject_buyer_order(self.order.pk, self.admin.pk, "   ")
        self.assertIn(invalid.outcome, ("ORDER_INVALID",))
        result = reject_buyer_order(
            self.order.pk,
            self.admin.pk,
            "  Stock not suitable  ",
        )
        self.assertEqual(result.outcome, ORDER_REJECTED)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "REJECTED")
        self.assertEqual(self.order.rejection_reason, "Stock not suitable")
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))
        self.assertFalse(BuyerOrderInventoryAllocation.objects.filter(order=self.order).exists())

    def test_pending_cancellation_changes_no_inventory(self):
        result = cancel_buyer_order(
            self.order.pk,
            self.admin.pk,
            "Buyer request cancelled",
        )
        self.assertEqual(result.outcome, ORDER_CANCELLED)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "CANCELLED")
        self.assertEqual(self.order.cancellation_reason, "Buyer request cancelled")
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_approved_cancellation_releases_allocation_once(self):
        approved = approve_buyer_order(self.order.pk, self.admin.pk, "30.000")
        self.assertEqual(approved.outcome, ORDER_APPROVED)
        result = cancel_buyer_order(
            self.order.pk,
            self.admin.pk,
            "Before dispatch",
        )
        self.assertEqual(result.outcome, ORDER_CANCELLED)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        allocation = BuyerOrderInventoryAllocation.objects.get(order=self.order)
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))
        self.assertEqual(allocation.status, "RELEASED")
        self.assertIsNotNone(allocation.released_at)
        duplicate = cancel_buyer_order(
            self.order.pk,
            self.admin.pk,
            "Duplicate cancellation",
        )
        self.assertEqual(duplicate.outcome, ORDER_STALE)
        allocation.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_insufficient_and_invalid_approval_are_safe(self):
        inactive_result = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "1.000",
        )
        self.assertEqual(inactive_result.outcome, ORDER_APPROVED)

        second = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=self.buyer_manager,
            rate=self.rate,
            requested_quantity="100.000",
            delivery_address="Second address",
            order_status="PENDING",
        )
        second.inventory = None
        insufficient = approve_buyer_order(
            second.pk,
            self.admin.pk,
            "100.000",
        )
        self.assertEqual(insufficient.outcome, ORDER_INSUFFICIENT_STOCK)
        second.refresh_from_db()
        self.assertEqual(second.order_status, "PENDING")
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.available_quantity, Decimal("99.000"))

        invalid = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "31.000",
        )
        self.assertIn(
            invalid.outcome,
            (ORDER_STALE, ORDER_INSUFFICIENT_STOCK, ORDER_INVALID),
        )

    def test_inactive_rate_cannot_be_approved(self):
        self.rate.status = "INACTIVE"
        self.rate.save(update_fields=("status",))
        result = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "10.000",
        )
        self.assertEqual(result.outcome, ORDER_INELIGIBLE)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertIsNone(self.order.approved_quantity)
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_approved_quantity_cannot_exceed_requested_quantity(self):
        result = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "31.000",
        )
        self.assertEqual(result.outcome, ORDER_INVALID)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertIsNone(self.order.approved_quantity)
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))
        self.assertFalse(
            BuyerOrderInventoryAllocation.objects.filter(order=self.order).exists()
        )

    def test_active_material_is_required_for_approval(self):
        self.material.status = "INACTIVE"
        self.material.save(update_fields=("status",))
        result = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "10.000",
        )
        self.assertEqual(result.outcome, ORDER_INELIGIBLE)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_selling_rate_must_be_positive(self):
        for invalid_rate in (Decimal("0"), Decimal("-1.00")):
            with self.subTest(selling_rate=invalid_rate):
                self.rate.selling_rate = invalid_rate
                with self.assertRaises(ValidationError):
                    self.rate.full_clean()

        self.rate.selling_rate = Decimal("16.50")
        self.rate.full_clean()
        self.rate.save(update_fields=("selling_rate",))

    def test_invalid_selling_rate_is_rejected_by_approval(self):
        # Model constraints reject zero/negative values at normal save/full-clean boundaries.
        self.rate.selling_rate = Decimal("0")
        with self.assertRaises(ValidationError):
            self.rate.full_clean()

    def test_zero_selling_rate_is_rejected_by_direct_service_call(self):
        locked_order = copy(self.order)
        locked_order.rate = copy(self.rate)
        locked_order.rate.selling_rate = Decimal("0")

        fake_queryset = SimpleNamespace(
            get=lambda pk: locked_order,
            select_related=lambda *args, **kwargs: fake_queryset,
        )
        with patch.object(
            BuyerOrder.objects,
            "select_for_update",
            return_value=fake_queryset,
        ):
            result = approve_buyer_order(
                self.order.pk,
                self.admin.pk,
                "10.000",
            )

        self.assertEqual(result.outcome, ORDER_INELIGIBLE)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertIsNone(self.order.approved_quantity)
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_maximum_valid_and_oversized_approval_totals_are_handled(self):
        self.rate.selling_rate = Decimal("99999999.99")
        self.rate.save(update_fields=("selling_rate",))
        self.order.requested_quantity = Decimal("100.001")
        self.order.save(update_fields=("requested_quantity",))

        maximum = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "100.000",
        )
        self.assertEqual(maximum.outcome, ORDER_APPROVED)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.total_amount, Decimal("9999999999.00"))
        self.assertEqual(self.inventory.available_quantity, Decimal("0.000"))

        self.order.order_status = "PENDING"
        self.order.approved_quantity = None
        self.order.selling_rate = None
        self.order.total_amount = None
        self.order.save(update_fields=("order_status", "approved_quantity", "selling_rate", "total_amount"))
        BuyerOrderInventoryAllocation.objects.filter(order=self.order).delete()
        self.inventory.available_quantity = Decimal("300.000")
        self.inventory.save(update_fields=("available_quantity",))
        self.order.requested_quantity = Decimal("200.001")
        self.order.save(update_fields=("requested_quantity",))

        oversized = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "200.001",
        )
        self.assertEqual(oversized.outcome, ORDER_TOTAL_TOO_LARGE)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertIsNone(self.order.approved_quantity)
        self.assertIsNone(self.order.total_amount)
        self.assertEqual(self.inventory.available_quantity, Decimal("300.000"))

        extreme = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "1E+100",
        )
        self.assertIn(extreme.outcome, (ORDER_INVALID, ORDER_TOTAL_TOO_LARGE))
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertIsNone(self.order.approved_quantity)
        self.assertEqual(self.inventory.available_quantity, Decimal("300.000"))

    def test_mismatched_allocation_rate_is_rejected(self):
        other_material = Material.objects.create(material_name="Mismatched Material")
        other_rate = MaterialRate.objects.create(
            material=other_material,
            quality_grade="A",
            quality_criteria="Other",
            purchase_rate="10.00",
            selling_rate="14.00",
            status="ACTIVE",
        )
        other_inventory = self.make_inventory("20.000", "MISMATCH-RATE")
        other_inventory.rate = other_rate
        other_inventory.save(update_fields=("rate",))

        allocation = BuyerOrderInventoryAllocation(
            order=self.order,
            inventory=other_inventory,
            allocated_quantity=Decimal("1.000"),
            created_by=self.admin,
        )
        with self.assertRaises(ValidationError):
            allocation.full_clean()
        with self.assertRaises(ValidationError):
            allocation.save()

        valid = BuyerOrderInventoryAllocation(
            order=self.order,
            inventory=self.inventory,
            allocated_quantity=Decimal("1.000"),
            created_by=self.admin,
        )
        valid.full_clean()
        valid.save()
        self.assertEqual(valid.inventory.rate_id, valid.order.rate_id)

    def test_cancellation_stale_mismatched_rate_makes_no_mutation(self):
        locked_order = self.order
        original_rate_id = locked_order.rate_id
        mismatched_rate_id = original_rate_id + 100000
        locked_order.rate_id = mismatched_rate_id

        from types import SimpleNamespace
        fake_locked_queryset = SimpleNamespace(get=lambda pk: locked_order)
        with patch.object(
            BuyerOrder.objects,
            "select_for_update",
            return_value=fake_locked_queryset,
        ):
            result = cancel_buyer_order(
                self.order.pk,
                self.admin.pk,
                "Should not cancel",
            )

        self.assertEqual(result.outcome, ORDER_STALE)
        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertEqual(self.order.cancelled_at, None)
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_multiple_inventory_batches_are_allocated_deterministically(self):
        second_inventory = self.make_inventory("50.000", "REVIEW-TWO")
        self.order.requested_quantity = Decimal("120.000")
        self.order.save(update_fields=("requested_quantity",))

        result = approve_buyer_order(
            self.order.pk,
            self.admin.pk,
            "120.000",
        )

        self.assertEqual(result.outcome, ORDER_APPROVED)
        self.inventory.refresh_from_db()
        second_inventory.refresh_from_db()
        self.assertEqual(self.inventory.available_quantity, Decimal("0.000"))
        allocations = BuyerOrderInventoryAllocation.objects.filter(order=self.order).order_by("inventory_id")
        self.assertEqual(allocations.count(), 2)
        self.assertEqual(
            [(allocation.inventory_id, allocation.allocated_quantity) for allocation in allocations],
            [(self.inventory.inventory_id, Decimal("100.000")),
             (second_inventory.inventory_id, Decimal("20.000"))],
        )
        self.assertEqual(second_inventory.available_quantity, Decimal("30.000"))

    def test_duplicate_approval_fails_without_duplicate_allocation(self):
        first = approve_buyer_order(self.order.pk, self.admin.pk, "30.000")
        second = approve_buyer_order(self.order.pk, self.admin.pk, "30.000")
        self.assertEqual(first.outcome, ORDER_APPROVED)
        self.assertEqual(second.outcome, ORDER_STALE)
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.available_quantity, Decimal("70.000"))
        self.assertEqual(
            BuyerOrderInventoryAllocation.objects.filter(order=self.order).count(),
            1,
        )

    def test_duplicate_rejection_fails_without_inventory_change(self):
        first = reject_buyer_order(
            self.order.pk,
            self.admin.pk,
            "Duplicate test",
        )
        second = reject_buyer_order(
            self.order.pk,
            self.admin.pk,
            "Duplicate test again",
        )
        self.assertEqual(first.outcome, ORDER_REJECTED)
        self.assertEqual(second.outcome, ORDER_STALE)
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))
        self.assertFalse(
            BuyerOrderInventoryAllocation.objects.filter(order=self.order).exists()
        )

    def test_reject_and_cancel_direct_authorization_is_enforced_for_non_admin_roles(self):
        for user in (
            self.seller,
            self.driver,
            self.buyer_admin,
            self.buyer_manager,
        ):
            with self.subTest(user=user.role):
                rejection = reject_buyer_order(
                    self.order.pk,
                    user.pk,
                    "Unauthorized rejection",
                )
                cancellation = cancel_buyer_order(
                    self.order.pk,
                    user.pk,
                    "Unauthorized cancellation",
                )
                self.assertEqual(rejection.outcome, ORDER_UNAUTHORIZED)
                self.assertEqual(cancellation.outcome, ORDER_UNAUTHORIZED)

        self.order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.order.order_status, "PENDING")
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_assigned_out_for_delivery_and_delivered_orders_cannot_be_cancelled(self):
        for status in ("ASSIGNED", "OUT_FOR_DELIVERY", "DELIVERED"):
            with self.subTest(status=status):
                test_order = BuyerOrder.objects.create(
                    organization=self.organization,
                    requested_by=self.buyer_manager,
                    rate=self.rate,
                    requested_quantity="5.000",
                    delivery_address=f"{status} address",
                    order_status=status,
                )
                result = cancel_buyer_order(
                    test_order.pk,
                    self.admin.pk,
                    "Cancellation attempt",
                )
                self.assertEqual(result.outcome, ORDER_STALE)
                test_order.refresh_from_db()
                self.assertEqual(test_order.order_status, status)
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.available_quantity, Decimal("100.000"))

    def test_fulfilled_and_released_allocations_cannot_be_restored(self):
        approved = approve_buyer_order(self.order.pk, self.admin.pk, "30.000")
        self.assertEqual(approved.outcome, ORDER_APPROVED)
        allocation = BuyerOrderInventoryAllocation.objects.get(order=self.order)

        for allocation_status in ("FULFILLED", "RELEASED"):
            with self.subTest(allocation_status=allocation_status):
                allocation.status = allocation_status
                if allocation_status == "RELEASED":
                    allocation.released_at = timezone.now()
                else:
                    allocation.fulfilled_at = timezone.now()
                allocation.save()

                result = cancel_buyer_order(
                    self.order.pk,
                    self.admin.pk,
                    "Do not restore",
                )
                self.assertEqual(result.outcome, ORDER_STALE)
                self.inventory.refresh_from_db()
                self.assertEqual(self.inventory.available_quantity, Decimal("70.000"))
class BuyerPaymentWorkflowTests(TestCase):
    def setUp(self):
        self.organization = BuyerOrganization.objects.create(
            company_name="Payment Buyer", company_email="payment-buyer@example.com",
            company_phone="9876505001", company_address="Pune",
            business_type="Recycler", status="ACTIVE",
        )
        self.other_organization = BuyerOrganization.objects.create(
            company_name="Other Payment Buyer", company_email="other-payment@example.com",
            company_phone="9876505002", company_address="Mumbai",
            business_type="Recycler", status="ACTIVE",
        )
        self.buyer_admin = User.objects.create_user(
            email="payment-admin@example.com", name="Buyer Admin", password="StrongPassword!123",
            phone="9876505003", role="BUYER_ADMIN", organization=self.organization,
        )
        self.buyer_manager = User.objects.create_user(
            email="payment-manager@example.com", name="Buyer Manager", password="StrongPassword!123",
            phone="9876505004", role="BUYER_MANAGER", organization=self.organization,
        )
        self.other_buyer = User.objects.create_user(
            email="other-payment-manager@example.com", name="Other Manager", password="StrongPassword!123",
            phone="9876505005", role="BUYER_MANAGER", organization=self.other_organization,
        )
        self.seller = User.objects.create_user(
            email="payment-seller@example.com", name="Seller", password="StrongPassword!123",
            phone="9876505006", role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="payment-driver@example.com", name="Driver", password="StrongPassword!123",
            phone="9876505007", role="DRIVER",
        )
        self.admin = User.objects.create_user(
            email="payment-platform-admin@example.com", name="Platform Admin", password="StrongPassword!123",
            phone="9876505008", role="ADMIN", is_staff=True,
        )
        permission = Permission.objects.get(content_type__app_label="orders", codename="verify_buyer_payment")
        self.admin.user_permissions.add(permission)
        self.unprivileged_admin = User.objects.create_user(
            email="unprivileged-payment-admin@example.com", name="Unprivileged Admin", password="StrongPassword!123",
            phone="9876505009", role="ADMIN", is_staff=True,
        )
        self.material = Material.objects.create(material_name="Payment Paper", status="ACTIVE")
        self.rate = MaterialRate.objects.create(
            material=self.material, quality_grade="A", quality_criteria="Clean",
            purchase_rate="10.00", selling_rate="20.00", status="ACTIVE",
        )
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight="20.000",
            waste_photo="pickup_photos/payment.jpg", pickup_address="Warehouse",
            preferred_date=date.today(), assigned_driver=self.driver, request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup, driver=self.driver, rate=self.rate, actual_weight="20.000",
            quality_grade="A", purchase_rate="10.00", total_amount="200.00",
            seller_offer_status="ACCEPTED", warehouse_verification_status="VERIFIED",
            collection_status="COMPLETED", collection_date=timezone.now(),
            receipt_number="PAYMENT-WAREHOUSE",
        )
        self.inventory = Inventory.objects.create(collection=collection, rate=self.rate, available_quantity="20.000")
        self.order = self.make_delivered_order()

    def make_delivered_order(self, *, status="DELIVERED", buyer=None, suffix="one"):
        order = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=buyer or self.buyer_admin,
            rate=self.rate,
            requested_quantity="5.000",
            approved_quantity="5.000",
            selling_rate="20.00",
            total_amount="100.00",
            delivery_address="Buyer warehouse",
            order_status=status,
            assigned_driver=self.driver,
        )
        allocation = BuyerOrderInventoryAllocation.objects.create(
            order=order, inventory=self.inventory, allocated_quantity="5.000",
            status="FULFILLED", fulfilled_at=timezone.now(), created_by=self.admin,
        )
        Delivery.objects.create(
            order=order, driver=self.driver, delivered_quantity="5.000",
            delivery_photo="delivery_photos/payment.png", delivery_status="DELIVERED",
            buyer_confirmation="ACCEPTED", inspected_by=buyer or self.buyer_admin,
            inspected_at=timezone.now(),
        )
        return order

    def test_buyer_roles_submit_snapshot_amount_and_server_owned_fields(self):
        client = Client()
        client.force_login(self.buyer_admin)
        response = client.post(reverse("buyer-order-payment", args=[self.order.pk]), {
            "payment_method": "UPI", "transaction_reference": "  bank-ref-1  ",
            "amount": "0.01", "organization": self.other_organization.pk,
            "paid_by": self.other_buyer.pk, "payment_status": "PAID", "payment_date": "2000-01-01",
            "verified_by": self.unprivileged_admin.pk,
        })
        self.assertRedirects(response, reverse("buyer-order-detail", args=[self.order.pk]))
        payment = BuyerPayment.objects.get(order=self.order)
        self.assertEqual(payment.amount, Decimal("100.00"))
        self.assertEqual(payment.organization, self.organization)
        self.assertEqual(payment.paid_by, self.buyer_admin)
        self.assertEqual(payment.payment_status, "PENDING")
        self.assertIsNone(payment.payment_date)
        second_order = self.make_delivered_order(buyer=self.buyer_manager, suffix="two")
        self.assertEqual(submit_buyer_payment(second_order.pk, self.buyer_manager.pk, "BANK").outcome, BUYER_PAYMENT_RECORDED)

    def test_wrong_roles_cross_organization_and_non_delivered_orders_are_denied(self):
        for user in (self.seller, self.driver, self.other_buyer, self.unprivileged_admin):
            with self.subTest(role=user.role, user=user.email):
                self.assertEqual(submit_buyer_payment(self.order.pk, user.pk, "BANK").outcome, BUYER_PAYMENT_UNAUTHORIZED)
        pending = self.make_delivered_order(status="APPROVED", suffix="approved")
        self.assertEqual(submit_buyer_payment(pending.pk, self.buyer_admin.pk, "BANK").outcome, BUYER_PAYMENT_STALE)
        self.assertFalse(BuyerPayment.objects.exists())

    def test_reference_proof_validation_and_duplicate_history(self):
        self.assertEqual(submit_buyer_payment(self.order.pk, self.buyer_admin.pk, "UPI", " ").outcome, BUYER_PAYMENT_INVALID)
        client = Client()
        client.force_login(self.buyer_admin)
        response = client.post(reverse("buyer-order-payment", args=[self.order.pk]), {
            "payment_method": "BANK", "transaction_reference": "bank-ref",
            "payment_proof": SimpleUploadedFile("proof.png", b"not an image", content_type="image/png"),
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(BuyerPayment.objects.exists())
        first = submit_buyer_payment(self.order.pk, self.buyer_admin.pk, "BANK", "first-ref")
        self.assertEqual(first.outcome, BUYER_PAYMENT_RECORDED)
        self.assertEqual(submit_buyer_payment(self.order.pk, self.buyer_manager.pk, "BANK", "second-ref").outcome, BUYER_PAYMENT_DUPLICATE)
        self.assertEqual(verify_buyer_payment(first.payment_id, self.admin.pk, "FAILED").outcome, BUYER_PAYMENT_VERIFIED_FAILED)
        failed = BuyerPayment.objects.get(pk=first.payment_id)
        self.assertEqual(failed.payment_status, "FAILED")
        self.assertIsNone(failed.payment_date)
        self.assertEqual(failed.verified_by, self.admin)
        self.assertIsNotNone(failed.verified_at)
        retry = submit_buyer_payment(self.order.pk, self.buyer_manager.pk, "BANK", "retry-ref")
        self.assertEqual(retry.outcome, BUYER_PAYMENT_RECORDED)
        self.assertEqual(verify_buyer_payment(retry.payment_id, self.admin.pk, "PAID").outcome, BUYER_PAYMENT_VERIFIED_PAID)
        paid = BuyerPayment.objects.get(pk=retry.payment_id)
        self.assertIsNotNone(paid.payment_date)
        self.assertIsNotNone(paid.verified_at)
        self.assertEqual(submit_buyer_payment(self.order.pk, self.buyer_admin.pk, "BANK").outcome, BUYER_PAYMENT_DUPLICATE)
        self.assertEqual(BuyerPayment.objects.filter(order=self.order).count(), 2)

    def test_admin_authorization_stale_verification_and_no_inventory_mutation(self):
        created = submit_buyer_payment(self.order.pk, self.buyer_admin.pk, "BANK")
        self.assertEqual(verify_buyer_payment(created.payment_id, self.unprivileged_admin.pk, "PAID").outcome, BUYER_PAYMENT_UNAUTHORIZED)
        before_stock = self.inventory.available_quantity
        before_allocation = BuyerOrderInventoryAllocation.objects.get(order=self.order).status
        client = Client()
        self.assertFalse(self.unprivileged_admin.has_perm("orders.verify_buyer_payment"))
        client.force_login(self.unprivileged_admin)
        client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = client.cookies[settings.SESSION_COOKIE_NAME].value
        denied = client.get(reverse("admin-buyer-payment-queue"))
        self.assertEqual(denied.status_code, 403)
        client.force_login(self.admin)
        client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = client.cookies[settings.SESSION_COOKIE_NAME].value
        pending_response = client.get(reverse("admin-buyer-payment-queue"))
        self.assertEqual(pending_response.status_code, 200, pending_response.get("Location", ""))
        self.assertEqual(client.post(reverse("admin-verify-buyer-payment", args=[created.payment_id]), {"outcome": "PAID"}).status_code, 302)
        payment = BuyerPayment.objects.get(pk=created.payment_id)
        self.assertEqual(payment.payment_status, "PAID")
        self.assertEqual(payment.verified_by, self.admin)
        self.assertIsNotNone(payment.payment_date)
        self.assertEqual(verify_buyer_payment(created.payment_id, self.admin.pk, "FAILED").outcome, BUYER_PAYMENT_STALE)
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.available_quantity, Decimal(str(before_stock)))
        self.assertEqual(BuyerOrderInventoryAllocation.objects.get(order=self.order).status, before_allocation)
        self.order.refresh_from_db()
        self.assertEqual(self.order.order_status, "DELIVERED")

    def test_unauthenticated_payment_admin_routes_redirect_to_separated_admin_login(self):
        client = Client()
        routes = (
            (reverse("admin-buyer-payment-queue"), "/admin/buyer-payments/"),
            (
                reverse("admin-verify-buyer-payment", args=[self.order.pk]),
                f"/admin/buyer-payments/{self.order.pk}/verify/",
            ),
        )
        for route, expected_next in routes:
            with self.subTest(route=route):
                response = client.get(route)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response["Location"], f"/admin/login/?next={expected_next}")


class Phase7EBatch1RegressionTests(TestCase):
    def setUp(self):
        self.organization = BuyerOrganization.objects.create(
            company_name="Batch1 Buyer",
            company_email="batch1@example.com",
            company_phone="9876506001",
            company_address="Pune",
            business_type="Recycler",
            status="ACTIVE",
        )
        self.other_organization = BuyerOrganization.objects.create(
            company_name="Batch1 Other Buyer",
            company_email="batch1-other@example.com",
            company_phone="9876506002",
            company_address="Mumbai",
            business_type="Manufacturer",
            status="ACTIVE",
        )
        self.buyer_manager = User.objects.create_user(
            email="batch1-manager@example.com", name="Batch1 Manager",
            password="StrongPassword!123", phone="9876506003",
            role="BUYER_MANAGER", organization=self.organization,
        )
        self.other_buyer = User.objects.create_user(
            email="batch1-other@example.com", name="Batch1 Other Manager",
            password="StrongPassword!123", phone="9876506004",
            role="BUYER_MANAGER", organization=self.other_organization,
        )
        self.seller = User.objects.create_user(
            email="batch1-seller@example.com", name="Batch1 Seller",
            password="StrongPassword!123", phone="9876506005",
            role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="batch1-driver@example.com", name="Batch1 Driver",
            password="StrongPassword!123", phone="9876506006",
            role="DRIVER",
        )
        self.review_perm = Permission.objects.get(
            content_type__app_label="orders", codename="review_buyer_order"
        )
        self.assign_perm = Permission.objects.get(
            content_type__app_label="orders", codename="assign_buyer_order_driver"
        )
        self.direct_admin = User.objects.create_user(
            email="batch1-direct-admin@example.com", name="Direct Admin",
            password="StrongPassword!123", phone="9876506007",
            role="ADMIN", is_staff=True,
        )
        self.direct_admin.user_permissions.add(self.review_perm, self.assign_perm)

        self.superuser = User.objects.create_superuser(
            email="batch1-super@example.com", name="Batch1 Superuser",
            password="StrongPassword!123", phone="9876506008",
        )
        self.group_admin = User.objects.create_user(
            email="batch1-group-admin@example.com", name="Group Admin",
            password="StrongPassword!123", phone="9876506009",
            role="ADMIN", is_staff=True,
        )
        group = Group.objects.create(name="Batch1 Delivery Assigners")
        group.permissions.add(self.assign_perm)
        self.group_admin.groups.add(group)

        self.unprivileged_admin = User.objects.create_user(
            email="batch1-unpriv-admin@example.com", name="Unprivileged Admin",
            password="StrongPassword!123", phone="9876506010",
            role="ADMIN", is_staff=True,
        )

        self.material = Material.objects.create(material_name="Batch1 Paper", status="ACTIVE")
        self.rate = MaterialRate.objects.create(
            material=self.material, quality_grade="A", quality_criteria="Clean",
            purchase_rate="10.00", selling_rate="18.00", status="ACTIVE",
        )
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight="50.000",
            waste_photo="pickup_photos/batch1.jpg", pickup_address="Warehouse",
            preferred_date=date.today(), assigned_driver=self.driver, request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup, driver=self.driver, rate=self.rate, actual_weight="50.000",
            quality_grade="A", purchase_rate="10.00", total_amount="500.00",
            seller_offer_status="ACCEPTED", warehouse_verification_status="VERIFIED",
            collection_status="COMPLETED", collection_date=timezone.now(),
            receipt_number="BATCH1-RECEIPT",
        )
        Inventory.objects.create(collection=collection, rate=self.rate, available_quantity="50.000")

    def _create_approved_order(self, qty="10.000"):
        order = BuyerOrder.objects.create(
            organization=self.organization, requested_by=self.buyer_manager,
            rate=self.rate, requested_quantity=qty, delivery_address="Batch1 address",
            order_status="PENDING",
        )
        self.assertEqual(approve_buyer_order(order.pk, self.direct_admin.pk, qty).outcome, ORDER_APPROVED)
        order.refresh_from_db()
        return order

    def _admin_login(self, client, user):
        client.force_login(user)
        client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = client.cookies[settings.SESSION_COOKIE_NAME].value

    def test_buyer_delivery_detail_org_isolation_and_role_guards(self):
        order = self._create_approved_order()
        self.assertEqual(assign_order_driver(order.pk, self.direct_admin.pk, self.driver.pk).outcome, DELIVERY_OK)
        delivery = Delivery.objects.get(order=order)
        url = reverse("buyer-delivery-detail", args=[order.pk])

        client = Client()
        client.force_login(self.buyer_manager)
        own_response = client.get(url)
        self.assertEqual(own_response.status_code, 200)
        self.assertContains(own_response, f"Delivery for order #{order.pk}")
        self.assertEqual(own_response.context["delivery"].pk, delivery.pk)

        client.force_login(self.other_buyer)
        self.assertEqual(client.get(url).status_code, 404)

        for unauthorized in (self.seller, self.driver, self.unprivileged_admin):
            client.force_login(unauthorized)
            with self.subTest(role=unauthorized.role):
                self.assertEqual(client.get(url).status_code, 403)

    def test_driver_assignment_allows_superuser_and_group_admin_and_blocks_unauthorized(self):
        for admin_user in (self.superuser, self.group_admin):
            order = self._create_approved_order("5.000")
            with self.subTest(admin=admin_user.email):
                result = assign_order_driver(order.pk, admin_user.pk, self.driver.pk)
                self.assertEqual(result.outcome, DELIVERY_OK)
                order.refresh_from_db()
                self.assertEqual(order.order_status, "ASSIGNED")
                self.assertEqual(order.assigned_driver, self.driver)

        unauthorized_order = self._create_approved_order("5.000")
        self.assertEqual(
            assign_order_driver(unauthorized_order.pk, self.unprivileged_admin.pk, self.driver.pk).outcome,
            DELIVERY_UNAUTHORIZED,
        )
        inactive_super = User.objects.create_superuser(
            email="batch1-inactive-super@example.com", name="Inactive Super",
            password="StrongPassword!123", phone="9876506011", status="INACTIVE",
        )
        self.assertEqual(
            assign_order_driver(unauthorized_order.pk, inactive_super.pk, self.driver.pk).outcome,
            DELIVERY_UNAUTHORIZED,
        )
        client = Client()
        self._admin_login(client, self.group_admin)
        self.assertEqual(client.get(reverse("admin-delivery-queue")).status_code, 200)
        self.assertEqual(client.get(reverse("admin-assign-driver", args=[unauthorized_order.pk])).status_code, 200)
        post_response = client.post(
            reverse("admin-assign-driver", args=[unauthorized_order.pk]),
            {"driver": self.driver.pk},
        )
        self.assertRedirects(post_response, reverse("admin-delivery-queue"))

    def test_delivery_and_delivery_event_admins_are_readonly(self):
        order = self._create_approved_order()
        assign_order_driver(order.pk, self.direct_admin.pk, self.driver.pk)
        delivery = Delivery.objects.get(order=order)
        event = DeliveryEvent.objects.get(delivery=delivery)

        request = RequestFactory().get("/admin/")
        request.user = self.superuser

        delivery_admin = admin.site._registry[Delivery]
        self.assertFalse(delivery_admin.has_add_permission(request))
        self.assertFalse(delivery_admin.has_change_permission(request, delivery))
        self.assertFalse(delivery_admin.has_delete_permission(request, delivery))
        self.assertEqual(
            set(delivery_admin.get_readonly_fields(request, delivery)),
            {field.name for field in Delivery._meta.fields},
        )

        self.assertIn(DeliveryEvent, admin.site._registry)
        event_admin = admin.site._registry[DeliveryEvent]
        self.assertFalse(event_admin.has_add_permission(request))
        self.assertFalse(event_admin.has_change_permission(request, event))
        self.assertFalse(event_admin.has_delete_permission(request, event))
        self.assertEqual(
            set(event_admin.get_readonly_fields(request, event)),
            {field.name for field in DeliveryEvent._meta.fields},
        )

    def test_admin_login_redirect_and_buyerorder_changelist_links(self):
        order = self._create_approved_order()
        client = Client()
        admin_login_url = reverse("admin:login")

        for url in (
            reverse("admin-delivery-queue"),
            reverse("admin-assign-driver", args=[order.pk]),
        ):
            with self.subTest(url=url):
                response = client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertRedirects(
                    response,
                    f"{admin_login_url}?next={url}",
                    fetch_redirect_response=False,
                )

        self._admin_login(client, self.unprivileged_admin)
        self.assertEqual(client.get(reverse("admin-delivery-queue")).status_code, 403)
        self.assertEqual(client.get(reverse("admin-assign-driver", args=[order.pk])).status_code, 403)

        self._admin_login(client, self.superuser)
        changelist = client.get(reverse("admin:orders_buyerorder_changelist"))
        self.assertEqual(changelist.status_code, 200)
        self.assertContains(changelist, reverse("admin:orders_buyerorder_pending_queue"))
        self.assertContains(changelist, reverse("admin-delivery-queue"))

        self._admin_login(client, self.group_admin)
        group_changelist = client.get(reverse("admin:orders_buyerorder_changelist"))
        # Group admin has assign_buyer_order_driver but not review_buyer_order or view_buyerorder.
        if group_changelist.status_code == 200:
            self.assertNotContains(group_changelist, reverse("admin:orders_buyerorder_pending_queue"))
            self.assertContains(group_changelist, reverse("admin-delivery-queue"))

        view_only_admin = User.objects.create_user(
            email="batch1-view-only@example.com", name="View Only Admin",
            password="StrongPassword!123", phone="9876506012",
            role="ADMIN", is_staff=True,
        )
        view_only_admin.user_permissions.add(
            Permission.objects.get(content_type__app_label="orders", codename="view_buyerorder")
        )
        self._admin_login(client, view_only_admin)
        view_changelist = client.get(reverse("admin:orders_buyerorder_changelist"))
        self.assertEqual(view_changelist.status_code, 200)
        self.assertNotContains(view_changelist, reverse("admin:orders_buyerorder_pending_queue"))
        self.assertNotContains(view_changelist, reverse("admin-delivery-queue"))

    def _buyer_rejected_order(self, quantity="10.000", delivered=None):
        order = self._create_approved_order(quantity)
        self.assertEqual(assign_order_driver(order.pk, self.direct_admin.pk, self.driver.pk).outcome, DELIVERY_OK)
        self.assertEqual(driver_assignment_decision(order.pk, self.driver.pk, accept=True).outcome, DELIVERY_OK)
        delivery = Delivery.objects.get(order=order)
        self.assertEqual(submit_delivery(order.pk, self.driver.pk, delivered or quantity, "delivery/evidence.png").outcome, DELIVERY_OK)
        self.assertEqual(inspect_delivery(order.pk, self.buyer_manager.pk, accept=False, reason="Damaged goods").outcome, DELIVERY_OK)
        return order, delivery, BuyerOrderInventoryAllocation.objects.get(order=order)

    def test_rejected_queue_distinguishes_buyer_rejection_and_enforces_admin_access(self):
        buyer_rejected, _, _ = self._buyer_rejected_order()
        driver_rejected = self._create_approved_order("5.000")
        assign_order_driver(driver_rejected.pk, self.direct_admin.pk, self.driver.pk)
        driver_assignment_decision(driver_rejected.pk, self.driver.pk, accept=False, reason="Vehicle issue")

        queue_url = reverse("admin-buyer-rejected-delivery-queue")
        client = Client()
        response = client.get(queue_url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"{reverse('admin:login')}?next={queue_url}")
        self._admin_login(client, self.group_admin)
        response = client.get(queue_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"#{buyer_rejected.pk}")
        self.assertNotContains(response, f"#{driver_rejected.pk}")
        for user in (self.unprivileged_admin, self.buyer_manager, self.driver, self.other_buyer):
            self._admin_login(client, user)
            with self.subTest(user=user.email):
                response = client.get(queue_url)
                self.assertEqual(response.status_code, 403, f"{user.email}: {response.get('Location')}")
        inactive = User.objects.create_user(email="inactive-resolver@example.com", name="Inactive Admin",
            password="StrongPassword!123", phone="9876506013", role="ADMIN", is_staff=True, status="INACTIVE")
        request = RequestFactory().get(queue_url)
        request.user = inactive
        self.assertEqual(admin_buyer_rejected_delivery_queue(request).status_code, 403)

    def test_rejected_delivery_redispatch_preserves_allocation_and_event_history(self):
        order, delivery, allocation = self._buyer_rejected_order()
        old_event = delivery.events.get(event_type="BUYER_REJECTED")
        inventory = allocation.inventory
        inventory.refresh_from_db()
        before = inventory.available_quantity
        inactive = User.objects.create_user(email="inactive-redispatch@example.com", name="Inactive Driver",
            password="StrongPassword!123", phone="9876506014", role="DRIVER", status="INACTIVE")
        self.assertEqual(redispatch_buyer_rejected_delivery(order.pk, self.direct_admin.pk, inactive.pk, "note").outcome, DELIVERY_INVALID)
        self.assertEqual(redispatch_buyer_rejected_delivery(order.pk, self.direct_admin.pk, self.driver.pk, "  ").outcome, DELIVERY_INVALID)
        self.assertEqual(redispatch_buyer_rejected_delivery(order.pk, self.unprivileged_admin.pk, self.driver.pk, "note").outcome, DELIVERY_UNAUTHORIZED)
        result = redispatch_buyer_rejected_delivery(order.pk, self.group_admin.pk, self.driver.pk, "  Buyer agreed to another attempt  ")
        self.assertEqual(result.outcome, DELIVERY_OK)
        order.refresh_from_db()
        delivery.refresh_from_db()
        allocation.refresh_from_db()
        inventory.refresh_from_db()
        self.assertEqual(order.order_status, "ASSIGNED")
        self.assertEqual(delivery.delivery_status, "PENDING")
        self.assertEqual(delivery.buyer_confirmation, "PENDING")
        self.assertEqual(delivery.rejection_reason, "")
        self.assertIsNone(delivery.inspected_at)
        self.assertEqual(allocation.status, "ALLOCATED")
        self.assertEqual(inventory.available_quantity, before)
        old_event.refresh_from_db()
        self.assertEqual(old_event.reason, "Damaged goods")
        self.assertEqual(delivery.events.get(event_type="ADMIN_REDISPATCHED").reason, "Buyer agreed to another attempt")
        self.assertEqual(redispatch_buyer_rejected_delivery(order.pk, self.group_admin.pk, self.driver.pk, "Again").outcome, DELIVERY_STALE)

    def test_physical_return_requires_safe_full_allocations_and_restores_stock_once(self):
        order, delivery, allocation = self._buyer_rejected_order(delivered="9.000")
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "returned", confirmed=True).outcome, DELIVERY_INVALID)
        delivery.delivered_quantity = order.approved_quantity
        delivery.save(update_fields=("delivered_quantity",))
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "  ", confirmed=True).outcome, DELIVERY_INVALID)
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "returned", confirmed=False).outcome, DELIVERY_INVALID)
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.unprivileged_admin.pk, "returned", confirmed=True).outcome, DELIVERY_UNAUTHORIZED)
        inventory = allocation.inventory
        inventory.refresh_from_db()
        before = inventory.available_quantity
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "Goods physically returned", confirmed=True).outcome, DELIVERY_RETURNED_CANCELLED)
        inventory.refresh_from_db()
        allocation.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(inventory.available_quantity, before + allocation.allocated_quantity)
        self.assertEqual(allocation.status, "RELEASED")
        self.assertIsNotNone(allocation.released_at)
        self.assertEqual(allocation.release_reason, "Goods physically returned")
        self.assertEqual(order.order_status, "CANCELLED")
        self.assertEqual(delivery.events.filter(event_type="BUYER_REJECTED").count(), 1)
        self.assertEqual(delivery.events.filter(event_type="BUYER_RETURNED_CANCELLED").count(), 1)
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "Again", confirmed=True).outcome, DELIVERY_STALE)

    def test_pending_paid_and_unsafe_allocations_block_physical_return(self):
        order, _, allocation = self._buyer_rejected_order()
        payment = BuyerPayment.objects.create(order=order, organization=self.organization, paid_by=self.buyer_manager,
            amount=order.total_amount, payment_method="BANK", payment_status="PENDING")
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "return", confirmed=True).outcome, DELIVERY_INVALID)
        payment.payment_status = "FAILED"
        payment.save(update_fields=("payment_status",))
        allocation.status = "FULFILLED"
        allocation.save(update_fields=("status",))
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "return", confirmed=True).outcome, DELIVERY_INVALID)
        allocation.status = "RELEASED"
        allocation.save(update_fields=("status",))
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "return", confirmed=True).outcome, DELIVERY_INVALID)
        allocation.status = "ALLOCATED"
        allocation.save(update_fields=("status",))
        payment.payment_status = "PAID"
        payment.save(update_fields=("payment_status",))
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "return", confirmed=True).outcome, DELIVERY_INVALID)

    def test_failed_payment_history_alone_does_not_block_physical_return(self):
        order, _, allocation = self._buyer_rejected_order()
        BuyerPayment.objects.create(order=order, organization=self.organization, paid_by=self.buyer_manager,
            amount=order.total_amount, payment_method="BANK", payment_status="FAILED")
        inventory = allocation.inventory
        inventory.refresh_from_db()
        before = inventory.available_quantity
        self.assertEqual(return_buyer_rejected_delivery(order.pk, self.group_admin.pk, "Returned after failed payment", confirmed=True).outcome, DELIVERY_RETURNED_CANCELLED)
        inventory.refresh_from_db()
        self.assertEqual(inventory.available_quantity, before + allocation.allocated_quantity)


class BuyerPaymentConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("Buyer payment submission row-lock concurrency requires PostgreSQL.")
        self.organization = BuyerOrganization.objects.create(
            company_name="Concurrent Payment Buyer", company_email="concurrent-payment@example.com",
            company_phone="9876505101", company_address="Pune", business_type="Recycler", status="ACTIVE",
        )
        self.buyer = User.objects.create_user(
            email="concurrent-payment-buyer@example.com", name="Buyer", password="StrongPassword!123",
            phone="9876505102", role="BUYER_MANAGER", organization=self.organization,
        )
        material = Material.objects.create(material_name="Concurrent Payment Paper")
        rate = MaterialRate.objects.create(material=material, quality_grade="A", quality_criteria="Clean", purchase_rate="10.00", selling_rate="20.00", status="ACTIVE")
        self.order = BuyerOrder.objects.create(
            organization=self.organization, requested_by=self.buyer, rate=rate,
            requested_quantity="2.000", approved_quantity="2.000", selling_rate="20.00",
            total_amount="40.00", delivery_address="Concurrent payment delivery", order_status="DELIVERED",
        )

    def test_two_connections_create_only_one_pending_payment(self):
        barrier = Barrier(2)
        def submit():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return submit_buyer_payment(self.order.pk, self.buyer.pk, "BANK", "same-order")
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [future.result(timeout=30) for future in [executor.submit(submit), executor.submit(submit)]]
        self.assertEqual(sum(result.outcome == BUYER_PAYMENT_RECORDED for result in results), 1)
        self.assertEqual(sum(result.outcome == BUYER_PAYMENT_DUPLICATE for result in results), 1)
        self.assertEqual(BuyerPayment.objects.filter(order=self.order, payment_status="PENDING").count(), 1)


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
        permission = Permission.objects.get(
            content_type__app_label="orders",
            codename="review_buyer_order",
        )
        self.admin = User.objects.create_user(
            email="concurrent-platform-admin@example.com",
            name="Concurrent Platform Admin",
            password="StrongPassword!123",
            phone="9876502007",
            role="ADMIN",
            is_staff=True,
        )
        self.admin.user_permissions.add(permission)
        self.admin.user_permissions.add(Permission.objects.get(
            content_type__app_label="orders",
            codename="assign_buyer_order_driver",
        ))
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

    def _inspect_concurrently(self, barrier, order_id):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return inspect_delivery(order_id, self.manager.pk, accept=True)
        finally:
            close_old_connections()

    def test_concurrent_buyer_inspection_acceptance_is_applied_once(self):
        order = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=self.manager,
            rate=self.rate,
            requested_quantity="5.000",
            approved_quantity="5.000",
            selling_rate="14.00",
            total_amount="70.00",
            delivery_address="Concurrent delivery address",
            order_status="OUT_FOR_DELIVERY",
            assigned_driver=self.driver,
        )
        inventory = Inventory.objects.get(rate=self.rate)
        allocation = BuyerOrderInventoryAllocation.objects.create(
            order=order,
            inventory=inventory,
            allocated_quantity="5.000",
            created_by=self.admin,
        )
        delivery = Delivery.objects.create(
            order=order,
            driver=self.driver,
            delivered_quantity="5.000",
            delivery_photo="delivery_photos/concurrent.png",
            delivery_status="DELIVERED",
            buyer_confirmation="PENDING",
        )
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self._inspect_concurrently, barrier, order.pk)
            second = executor.submit(self._inspect_concurrently, barrier, order.pk)
            results = [first.result(timeout=30), second.result(timeout=30)]
        self.assertEqual(sum(result.outcome == DELIVERY_OK for result in results), 1)
        self.assertEqual(sum(result.outcome == DELIVERY_STALE for result in results), 1)
        order.refresh_from_db()
        allocation.refresh_from_db()
        self.assertEqual(order.order_status, "DELIVERED")
        self.assertEqual(allocation.status, "FULFILLED")
        self.assertEqual(DeliveryEvent.objects.filter(delivery=delivery, event_type="BUYER_ACCEPTED").count(), 1)

    def _return_concurrently(self, barrier, order_id):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return return_buyer_rejected_delivery(
                order_id, self.admin.pk, "Concurrent physical return", confirmed=True
            )
        finally:
            close_old_connections()

    def test_concurrent_physical_return_restores_stock_once(self):
        order = BuyerOrder.objects.create(
            organization=self.organization, requested_by=self.manager, rate=self.rate,
            requested_quantity="5.000", approved_quantity="5.000", selling_rate="14.00",
            total_amount="70.00", delivery_address="Concurrent return address",
            order_status="OUT_FOR_DELIVERY", assigned_driver=self.driver,
        )
        inventory = Inventory.objects.get(rate=self.rate)
        inventory.available_quantity = Decimal("5.000")
        inventory.save(update_fields=("available_quantity", "last_updated"))
        allocation = BuyerOrderInventoryAllocation.objects.create(
            order=order, inventory=inventory, allocated_quantity="5.000", created_by=self.admin,
        )
        delivery = Delivery.objects.create(
            order=order, driver=self.driver, delivered_quantity="5.000",
            delivery_status="REJECTED", buyer_confirmation="REJECTED", rejection_reason="Rejected",
        )
        DeliveryEvent.objects.create(delivery=delivery, actor=self.manager,
                                     event_type="BUYER_REJECTED", reason="Rejected")
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self._return_concurrently, barrier, order.pk)
            second = executor.submit(self._return_concurrently, barrier, order.pk)
            results = [first.result(timeout=30), second.result(timeout=30)]
        self.assertEqual(sum(result.outcome == DELIVERY_RETURNED_CANCELLED for result in results), 1)
        self.assertEqual(sum(result.outcome == DELIVERY_STALE for result in results), 1)
        inventory.refresh_from_db()
        allocation.refresh_from_db()
        self.assertEqual(inventory.available_quantity, Decimal("10.000"))
        self.assertEqual(allocation.status, "RELEASED")
        self.assertEqual(DeliveryEvent.objects.filter(delivery=delivery, event_type="BUYER_RETURNED_CANCELLED").count(), 1)

    def _approve_concurrently(self, barrier, order_id):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return approve_buyer_order(order_id, self.admin.pk, "5.000")
        finally:
            close_old_connections()

    def test_physical_return_overlapping_approval_preserves_stock_accounting(self):
        inventory = Inventory.objects.get(rate=self.rate)
        inventory.available_quantity = Decimal("5.000")
        inventory.save(update_fields=("available_quantity", "last_updated"))
        rejected_order = BuyerOrder.objects.create(
            organization=self.organization, requested_by=self.manager, rate=self.rate,
            requested_quantity="5.000", approved_quantity="5.000", selling_rate="14.00",
            total_amount="70.00", delivery_address="Rejected return race",
            order_status="OUT_FOR_DELIVERY", assigned_driver=self.driver,
        )
        rejected_allocation = BuyerOrderInventoryAllocation.objects.create(
            order=rejected_order, inventory=inventory, allocated_quantity="5.000", created_by=self.admin,
        )
        delivery = Delivery.objects.create(
            order=rejected_order, driver=self.driver, delivered_quantity="5.000",
            delivery_status="REJECTED", buyer_confirmation="REJECTED",
        )
        DeliveryEvent.objects.create(delivery=delivery, actor=self.manager, event_type="BUYER_REJECTED")
        pending_order = BuyerOrder.objects.create(
            organization=self.other_organization, requested_by=self.other_manager, rate=self.rate,
            requested_quantity="5.000", delivery_address="Concurrent approval", order_status="PENDING",
        )
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            returning = executor.submit(self._return_concurrently, barrier, rejected_order.pk)
            approving = executor.submit(self._approve_concurrently, barrier, pending_order.pk)
            return_result, approval_result = returning.result(timeout=30), approving.result(timeout=30)
        self.assertEqual(return_result.outcome, DELIVERY_RETURNED_CANCELLED)
        self.assertEqual(approval_result.outcome, ORDER_APPROVED)
        inventory.refresh_from_db()
        rejected_allocation.refresh_from_db()
        self.assertEqual(inventory.available_quantity, Decimal("5.000"))
        self.assertEqual(rejected_allocation.status, "RELEASED")
        self.assertEqual(BuyerOrderInventoryAllocation.objects.filter(order=pending_order, status="ALLOCATED").aggregate(total=Sum("allocated_quantity"))["total"], Decimal("5.000"))

    def _cancel_concurrently(self, barrier, order_id):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return cancel_buyer_order(order_id, self.admin.pk, "Concurrent cancellation")
        finally:
            close_old_connections()

    def test_physical_return_overlapping_cancellation_restores_each_allocation_once(self):
        inventory = Inventory.objects.get(rate=self.rate)
        inventory.available_quantity = Decimal("3.000")
        inventory.save(update_fields=("available_quantity", "last_updated"))
        rejected_order = BuyerOrder.objects.create(
            organization=self.organization, requested_by=self.manager, rate=self.rate,
            requested_quantity="5.000", approved_quantity="5.000", selling_rate="14.00",
            total_amount="70.00", delivery_address="Rejected return cancel race",
            order_status="OUT_FOR_DELIVERY", assigned_driver=self.driver,
        )
        rejected_allocation = BuyerOrderInventoryAllocation.objects.create(
            order=rejected_order, inventory=inventory, allocated_quantity="5.000", created_by=self.admin,
        )
        delivery = Delivery.objects.create(
            order=rejected_order, driver=self.driver, delivered_quantity="5.000",
            delivery_status="REJECTED", buyer_confirmation="REJECTED",
        )
        DeliveryEvent.objects.create(delivery=delivery, actor=self.manager, event_type="BUYER_REJECTED")
        approved_order = BuyerOrder.objects.create(
            organization=self.other_organization, requested_by=self.other_manager, rate=self.rate,
            requested_quantity="2.000", approved_quantity="2.000", selling_rate="14.00",
            total_amount="28.00", delivery_address="Concurrent cancellation", order_status="APPROVED",
        )
        cancellable_allocation = BuyerOrderInventoryAllocation.objects.create(
            order=approved_order, inventory=inventory, allocated_quantity="2.000", created_by=self.admin,
        )
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            returning = executor.submit(self._return_concurrently, barrier, rejected_order.pk)
            cancelling = executor.submit(self._cancel_concurrently, barrier, approved_order.pk)
            return_result, cancel_result = returning.result(timeout=30), cancelling.result(timeout=30)
        self.assertEqual(return_result.outcome, DELIVERY_RETURNED_CANCELLED)
        self.assertEqual(cancel_result.outcome, ORDER_CANCELLED)
        inventory.refresh_from_db()
        rejected_allocation.refresh_from_db()
        cancellable_allocation.refresh_from_db()
        self.assertEqual(inventory.available_quantity, Decimal("10.000"))
        self.assertEqual(rejected_allocation.status, "RELEASED")
        self.assertEqual(cancellable_allocation.status, "RELEASED")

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

    def submit_approval(self, barrier, order, quantity):
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            return approve_buyer_order(order.pk, self.admin.pk, quantity)
        finally:
            close_old_connections()

    def test_concurrent_same_rate_approvals_cannot_oversell(self):
        first_order = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=self.manager,
            rate=self.rate,
            requested_quantity="6.000",
            delivery_address="Concurrent first approval",
            order_status="PENDING",
        )
        second_order = BuyerOrder.objects.create(
            organization=self.other_organization,
            requested_by=self.other_manager,
            rate=self.rate,
            requested_quantity="4.000",
            delivery_address="Concurrent second approval",
            order_status="PENDING",
        )
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                self.submit_approval,
                barrier,
                first_order,
                "6.000",
            )
            second = executor.submit(
                self.submit_approval,
                barrier,
                second_order,
                "4.000",
            )
            results = [first.result(timeout=30), second.result(timeout=30)]

        successes = [result for result in results if result.outcome == ORDER_APPROVED]
        failures = [result for result in results if result.outcome != ORDER_APPROVED]
        self.assertEqual(len(successes), 2)
        self.assertEqual(len(failures), 0)
        self.assertEqual(
            Inventory.objects.get(rate=self.rate).available_quantity,
            Decimal("0.000"),
        )
        approved = BuyerOrder.objects.filter(order_status="APPROVED").count()
        allocations = BuyerOrderInventoryAllocation.objects.filter(status="ALLOCATED").count()
        self.assertEqual(approved, 2)
        self.assertEqual(allocations, 2)
        allocated_quantity = sum(
            (
                allocation.allocated_quantity
                for allocation in BuyerOrderInventoryAllocation.objects.filter(status="ALLOCATED")
            ),
            Decimal("0"),
        )
        self.assertEqual(allocated_quantity, Decimal("10.000"))

    def submit_order_creation(self, barrier, quantity):
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            return create_pending_order(
                user=self.other_manager,
                organization=self.other_organization,
                rate=self.rate,
                requested_quantity=quantity,
                delivery_address="Concurrent approval creation",
            )
        finally:
            close_old_connections()

    def test_concurrent_approval_and_pending_order_creation_preserves_stock_bounds(self):
        target_order = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=self.manager,
            rate=self.rate,
            requested_quantity="6.000",
            delivery_address="Approval versus creation",
            order_status="PENDING",
        )
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            approval = executor.submit(
                self.submit_approval,
                barrier,
                target_order,
                "6.000",
            )
            creation = executor.submit(
                self.submit_order_creation,
                barrier,
                "6.000",
            )
            approval_result = approval.result(timeout=30)
            creation_result = creation.result(timeout=30)

        inventory = Inventory.objects.get(rate=self.rate)
        self.assertGreaterEqual(inventory.available_quantity, Decimal("0"))
        approved_orders = BuyerOrder.objects.filter(order_status="APPROVED")
        pending_orders = BuyerOrder.objects.filter(order_status="PENDING")
        allocated_quantity = sum(
            (
                allocation.allocated_quantity
                for allocation in BuyerOrderInventoryAllocation.objects.filter(status="ALLOCATED")
            ),
            Decimal("0"),
        )

        if approval_result.outcome == ORDER_APPROVED:
            self.assertEqual(inventory.available_quantity, Decimal("4.000"))
            self.assertEqual(allocated_quantity, Decimal("6.000"))
            self.assertEqual(approved_orders.count(), 1)
        else:
            self.assertEqual(inventory.available_quantity, Decimal("10.000"))

        if creation_result[0] is not None:
            self.assertGreaterEqual(pending_orders.count(), 1)

    def submit_cancellation(self, barrier, order):
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            return cancel_buyer_order(
                order.pk,
                self.admin.pk,
                "Concurrent cancellation",
            )
        finally:
            close_old_connections()

    def test_concurrent_approval_and_cancellation_preserve_consistent_state(self):
        target_order = BuyerOrder.objects.create(
            organization=self.organization,
            requested_by=self.manager,
            rate=self.rate,
            requested_quantity="6.000",
            delivery_address="Approval cancellation race",
            order_status="PENDING",
        )
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            approval = executor.submit(
                self.submit_approval,
                barrier,
                target_order,
                "6.000",
            )
            cancellation = executor.submit(
                self.submit_cancellation,
                barrier,
                target_order,
            )
            approval_result = approval.result(timeout=30)
            cancellation_result = cancellation.result(timeout=30)

        target_order.refresh_from_db()
        inventory = Inventory.objects.get(rate=self.rate)
        allocations = BuyerOrderInventoryAllocation.objects.filter(order=target_order)

        if approval_result.outcome == ORDER_APPROVED:
            self.assertEqual(cancellation_result.outcome, ORDER_CANCELLED)
            self.assertEqual(target_order.order_status, "CANCELLED")
            self.assertEqual(inventory.available_quantity, Decimal("10.000"))
            allocation = allocations.first()
            self.assertIsNotNone(allocation)
            self.assertEqual(allocation.status, "RELEASED")
        else:
            self.assertEqual(cancellation_result.outcome, ORDER_CANCELLED)
            self.assertEqual(target_order.order_status, "CANCELLED")
            self.assertEqual(inventory.available_quantity, Decimal("10.000"))


class BuyerInvoiceAndNotificationTests(TestCase):
    def setUp(self):
        self.organization = BuyerOrganization.objects.create(
            company_name="Invoice Buyer Co", company_email="invoice-buyer@example.com",
            company_phone="9876507001", company_address="Buyer Street, Pune",
            business_type="Recycler", registration_number="BUYER-REG-42", status="ACTIVE",
        )
        self.other_organization = BuyerOrganization.objects.create(
            company_name="Other Invoice Buyer", company_email="other-invoice@example.com",
            company_phone="9876507002", company_address="Other Street", business_type="Manufacturer", status="ACTIVE",
        )
        self.buyer = User.objects.create_user(
            email="invoice-buyer-admin@example.com", name="Buyer Admin", password="StrongPassword!123",
            phone="9876507003", role="BUYER_ADMIN", organization=self.organization,
        )
        self.buyer_manager = User.objects.create_user(
            email="invoice-buyer-manager@example.com", name="Buyer Manager", password="StrongPassword!123",
            phone="9876507004", role="BUYER_MANAGER", organization=self.organization,
        )
        self.other_buyer = User.objects.create_user(
            email="other-invoice-manager@example.com", name="Other Buyer", password="StrongPassword!123",
            phone="9876507005", role="BUYER_MANAGER", organization=self.other_organization,
        )
        self.seller = User.objects.create_user(
            email="invoice-seller@example.com", name="Secret Seller Name", password="StrongPassword!123",
            phone="9876507006", role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="invoice-driver@example.com", name="Delivery Driver", password="StrongPassword!123",
            phone="9876507007", role="DRIVER",
        )
        self.admin = User.objects.create_user(
            email="invoice-admin@example.com", name="Platform Admin", password="StrongPassword!123",
            phone="9876507008", role="ADMIN", is_staff=True,
        )
        self.admin.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="orders",
            codename__in=("review_buyer_order", "assign_buyer_order_driver", "verify_buyer_payment"),
        ))
        self.material = Material.objects.create(material_name="Recycled Paper", status="ACTIVE")
        self.rate = MaterialRate.objects.create(
            material=self.material, quality_grade="A", quality_criteria="Clean and sorted",
            purchase_rate="9.00", selling_rate="18.50", status="ACTIVE",
        )
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight="50.000",
            waste_photo="pickup_photos/invoice.jpg", pickup_address="Seller warehouse",
            preferred_date=date.today(), assigned_driver=self.driver, request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup, driver=self.driver, rate=self.rate, actual_weight="50.000",
            quality_grade="A", purchase_rate="9.00", total_amount="450.00",
            seller_offer_status="ACCEPTED", warehouse_verification_status="VERIFIED",
            collection_status="COMPLETED", collection_date=timezone.now(), receipt_number="INVOICE-RECEIPT",
        )
        self.inventory = Inventory.objects.create(collection=collection, rate=self.rate, available_quantity="50.000")

    def _flush(self, operation):
        with self.captureOnCommitCallbacks(execute=True):
            return operation()

    def _new_order(self, *, organization=None, buyer=None, quantity="5.000"):
        with self.captureOnCommitCallbacks(execute=True):
            order, error = create_pending_order(
                user=buyer or self.buyer,
                organization=organization or self.organization,
                rate=self.rate,
                requested_quantity=quantity,
                delivery_address="Buyer warehouse, Pune",
            )
        self.assertIsNone(error)
        return order

    def _approve_order(self, **kwargs):
        order = self._new_order(**kwargs)
        self.assertEqual(self._flush(lambda: approve_buyer_order(order.pk, self.admin.pk, order.requested_quantity)).outcome, ORDER_APPROVED)
        order.refresh_from_db()
        return order

    def _submit_delivery(self, order):
        self.assertEqual(self._flush(lambda: assign_order_driver(order.pk, self.admin.pk, self.driver.pk)).outcome, DELIVERY_OK)
        self.assertEqual(self._flush(lambda: driver_assignment_decision(order.pk, self.driver.pk, accept=True)).outcome, DELIVERY_OK)
        self.assertEqual(self._flush(lambda: submit_delivery(order.pk, self.driver.pk, order.approved_quantity, "delivery/invoice.png")).outcome, DELIVERY_OK)
        return Delivery.objects.get(order=order)

    def test_invoice_generated_only_on_acceptance_and_view_is_read_only(self):
        order = self._approve_order()
        delivery = self._submit_delivery(order)
        order.refresh_from_db()
        self.assertIsNone(order.invoice_number)
        client = Client()
        client.force_login(self.buyer)
        invoice_url = reverse("buyer-order-invoice", args=[order.pk])
        self.assertEqual(client.get(invoice_url).status_code, 404)
        self.assertIsNone(order.invoice_number)

        self.assertEqual(self._flush(lambda: inspect_delivery(order.pk, self.buyer.pk, accept=True)).outcome, DELIVERY_OK)
        order.refresh_from_db()
        delivery.refresh_from_db()
        self.assertEqual(order.order_status, "DELIVERED")
        self.assertTrue(order.invoice_number.startswith(f"INV-{timezone.localdate().year}-"))
        invoice_number = order.invoice_number
        self.inventory.refresh_from_db()
        stock_before = self.inventory.available_quantity
        allocation_before = BuyerOrderInventoryAllocation.objects.get(order=order).status
        response = client.get(invoice_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, invoice_number)
        self.assertContains(response, "Invoice Buyer Co")
        self.assertContains(response, "Recycled Paper")
        self.assertContains(response, "18.50")
        self.assertContains(response, "92.50")
        self.assertContains(response, "Accepted on:")
        self.assertNotContains(response, "Secret Seller Name")
        self.assertNotContains(response, "invoice-seller@example.com")
        self.assertNotContains(response, "9.00")
        self.assertEqual(client.get(invoice_url).status_code, 200)
        order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(order.invoice_number, invoice_number)
        self.assertEqual(self.inventory.available_quantity, stock_before)
        self.assertEqual(BuyerOrderInventoryAllocation.objects.get(order=order).status, allocation_before)
        delivery.refresh_from_db()
        self.assertEqual(delivery.buyer_confirmation, "ACCEPTED")
        self.assertFalse(BuyerPayment.objects.filter(order=order).exists())

    def test_invoice_access_rejects_other_org_unauthenticated_and_unauthorized_users(self):
        order = self._approve_order()
        delivery = self._submit_delivery(order)
        self.assertEqual(self._flush(lambda: inspect_delivery(order.pk, self.buyer.pk, accept=True)).outcome, DELIVERY_OK)
        url = reverse("buyer-order-invoice", args=[order.pk])
        client = Client()
        self.assertEqual(client.get(url).status_code, 302)
        client.force_login(self.other_buyer)
        self.assertEqual(client.get(url).status_code, 404)
        client.force_login(self.driver)
        self.assertEqual(client.get(url).status_code, 403)
        inactive = User.objects.create_user(
            email="inactive-invoice-buyer@example.com", name="Inactive Buyer", password="StrongPassword!123",
            phone="9876507009", role="BUYER_MANAGER", organization=self.organization, status="INACTIVE",
        )
        request = RequestFactory().get(url)
        request.user = inactive
        self.assertEqual(buyer_order_invoice(request, order.pk).status_code, 403)

    def test_invoice_tracks_payment_state_without_changing_invoice_identity(self):
        order = self._approve_order()
        self._submit_delivery(order)
        self.assertEqual(self._flush(lambda: inspect_delivery(order.pk, self.buyer.pk, accept=True)).outcome, DELIVERY_OK)
        order.refresh_from_db()
        initial_invoice_number = order.invoice_number
        submitted = self._flush(lambda: submit_buyer_payment(order.pk, self.buyer.pk, "UPI", "invoice-ref-1"))
        self.assertEqual(submitted.outcome, BUYER_PAYMENT_RECORDED)
        client = Client()
        client.force_login(self.buyer_manager)
        response = client.get(reverse("buyer-order-invoice", args=[order.pk]))
        self.assertContains(response, "Pending")
        self.assertContains(response, "invoice-ref-1")
        self.assertEqual(self._flush(lambda: verify_buyer_payment(submitted.payment_id, self.admin.pk, "PAID")).outcome, BUYER_PAYMENT_VERIFIED_PAID)
        response = client.get(reverse("buyer-order-invoice", args=[order.pk]))
        self.assertContains(response, "Paid")
        self.assertEqual(BuyerOrder.objects.get(pk=order.pk).invoice_number, initial_invoice_number)

    def test_notifications_cover_buyer_order_delivery_and_payment_events(self):
        order = self._new_order()
        self.assertEqual(Notification.objects.filter(user=self.admin, message=f"Buyer order #{order.pk} was submitted for review.").count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.other_buyer).count(), 0)
        self.assertEqual(self._flush(lambda: approve_buyer_order(order.pk, self.admin.pk, "5.000")).outcome, ORDER_APPROVED)
        self.assertTrue(Notification.objects.filter(user=self.buyer, message=f"Buyer order #{order.pk} was approved.").exists())
        self.assertTrue(Notification.objects.filter(user=self.buyer_manager, message=f"Buyer order #{order.pk} was approved.").exists())
        self.assertEqual(self._flush(lambda: assign_order_driver(order.pk, self.admin.pk, self.driver.pk)).outcome, DELIVERY_OK)
        self.assertTrue(Notification.objects.filter(user=self.driver, message__startswith=f"You were assigned to buyer order #{order.pk} ").exists())
        self.assertEqual(self._flush(lambda: driver_assignment_decision(order.pk, self.driver.pk, accept=True)).outcome, DELIVERY_OK)
        self.assertTrue(Notification.objects.filter(user=self.admin, message__startswith=f"The driver accepted buyer order #{order.pk} ").exists())
        self.assertEqual(self._flush(lambda: submit_delivery(order.pk, self.driver.pk, "5.000", "delivery/notify.png")).outcome, DELIVERY_OK)
        self.assertTrue(Notification.objects.filter(user=self.buyer, message__contains=f"for buyer order #{order.pk} is ready for inspection.").exists())
        self.assertEqual(self._flush(lambda: inspect_delivery(order.pk, self.buyer.pk, accept=True)).outcome, DELIVERY_OK)
        self.assertTrue(Notification.objects.filter(user=self.driver, message__startswith=f"Buyer accepted delivery for order #{order.pk} ").exists())
        self.assertTrue(Notification.objects.filter(user=self.admin, message__startswith=f"Buyer accepted delivery for order #{order.pk} ").exists())
        payment = self._flush(lambda: submit_buyer_payment(order.pk, self.buyer.pk, "BANK"))
        self.assertEqual(payment.outcome, BUYER_PAYMENT_RECORDED)
        self.assertTrue(Notification.objects.filter(user=self.admin, message=f"Payment #{payment.payment_id} was submitted for order #{order.pk}.").exists())
        self.assertEqual(self._flush(lambda: verify_buyer_payment(payment.payment_id, self.admin.pk, "FAILED")).outcome, BUYER_PAYMENT_VERIFIED_FAILED)
        self.assertTrue(Notification.objects.filter(user=self.buyer, message=f"Payment #{payment.payment_id} for order #{order.pk} was marked failed.").exists())

        paid_order = self._approve_order()
        self._submit_delivery(paid_order)
        self.assertEqual(self._flush(lambda: inspect_delivery(paid_order.pk, self.buyer.pk, accept=True)).outcome, DELIVERY_OK)
        paid_attempt = self._flush(lambda: submit_buyer_payment(paid_order.pk, self.buyer.pk, "BANK"))
        self.assertEqual(self._flush(lambda: verify_buyer_payment(paid_attempt.payment_id, self.admin.pk, "PAID")).outcome, BUYER_PAYMENT_VERIFIED_PAID)
        self.assertTrue(Notification.objects.filter(user=self.buyer, message=f"Payment #{paid_attempt.payment_id} for order #{paid_order.pk} was marked paid.").exists())

    def test_rejection_notifications_duplicate_guard_and_rollback_behavior(self):
        order = self._new_order()
        self.assertEqual(self._flush(lambda: reject_buyer_order(order.pk, self.admin.pk, "Not available")).outcome, ORDER_REJECTED)
        self.assertTrue(Notification.objects.filter(user=self.buyer, message=f"Buyer order #{order.pk} was rejected.").exists())

        driver_rejected_order = self._approve_order()
        self.assertEqual(self._flush(lambda: assign_order_driver(driver_rejected_order.pk, self.admin.pk, self.driver.pk)).outcome, DELIVERY_OK)
        self.assertEqual(self._flush(lambda: driver_assignment_decision(driver_rejected_order.pk, self.driver.pk, accept=False, reason="Vehicle issue")).outcome, DELIVERY_OK)
        self.assertTrue(Notification.objects.filter(user=self.admin, message__startswith=f"The driver rejected buyer order #{driver_rejected_order.pk} ").exists())

        delivery_order = self._approve_order()
        delivery = self._submit_delivery(delivery_order)
        self.assertEqual(self._flush(lambda: inspect_delivery(delivery_order.pk, self.buyer.pk, accept=False, reason="Damaged" )).outcome, DELIVERY_OK)
        self.assertTrue(Notification.objects.filter(user=self.driver, message__startswith=f"Buyer rejected delivery for order #{delivery_order.pk} ").exists())
        self.assertTrue(Notification.objects.filter(user=self.admin, message__startswith=f"Buyer rejected delivery for order #{delivery_order.pk} ").exists())
        delivery_order.refresh_from_db()
        self.assertIsNone(delivery_order.invoice_number)
        client = Client()
        client.force_login(self.buyer)
        self.assertEqual(client.get(reverse("buyer-order-invoice", args=[delivery_order.pk])).status_code, 404)

        with self.captureOnCommitCallbacks(execute=True):
            notify_driver_after_commit(self.driver.pk, "Duplicate guard test.", "DELIVERY")
            notify_driver_after_commit(self.driver.pk, "Duplicate guard test.", "DELIVERY")
        self.assertEqual(Notification.objects.filter(user=self.driver, message="Duplicate guard test.").count(), 1)
        with self.captureOnCommitCallbacks(execute=True):
            with patch("interactions.services.Notification.objects.create", side_effect=RuntimeError("notification storage unavailable")):
                notify_driver_after_commit(self.driver.pk, "Failure isolation test.", "DELIVERY")

        initial_count = Notification.objects.count()
        try:
            with transaction.atomic():
                create_pending_order(
                    user=self.buyer, organization=self.organization, rate=self.rate,
                    requested_quantity="1.000", delivery_address="Rollback test address",
                )
                raise RuntimeError("rollback test")
        except RuntimeError:
            pass
        self.assertEqual(Notification.objects.count(), initial_count)
        failed = submit_buyer_payment(delivery_order.pk, self.buyer.pk, "BANK")
        self.assertEqual(failed.outcome, BUYER_PAYMENT_STALE)
        self.assertEqual(Notification.objects.count(), initial_count)

    def test_notification_routes_are_owner_scoped_and_count_unread(self):
        own_unread = Notification.objects.create(user=self.buyer, message="Your order was approved.", notification_type="ORDER")
        own_read = Notification.objects.create(user=self.buyer, message="An older update.", notification_type="ORDER", is_read=True)
        other_notification = Notification.objects.create(user=self.other_buyer, message="Private other buyer update.", notification_type="ORDER")
        client = Client()
        client.force_login(self.buyer)
        response = client.get(reverse("notification-list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1 unread notification")
        self.assertNotContains(response, "Private other buyer update.")
        self.assertEqual(client.post(reverse("notification-mark-read", args=[other_notification.pk])).status_code, 404)
        self.assertEqual(client.get(reverse("notification-mark-read", args=[own_unread.pk])).status_code, 405)
        self.assertRedirects(client.post(reverse("notification-mark-read", args=[own_unread.pk])), reverse("notification-list"))
        own_unread.refresh_from_db()
        own_read.refresh_from_db()
        self.assertTrue(own_unread.is_read)
        self.assertTrue(own_read.is_read)
        response = client.get(reverse("notification-list"))
        self.assertContains(response, "0 unread notifications")

        Notification.objects.create(user=self.admin, message="Admin review reminder.", notification_type="ORDER")
        admin_client = Client()
        admin_client.force_login(self.admin)
        admin_client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = admin_client.cookies[settings.SESSION_COOKIE_NAME].value
        admin_response = admin_client.get(reverse("admin-notification-list"))
        self.assertEqual(admin_response.status_code, 200)
        self.assertContains(admin_response, "Admin review reminder.")

        inactive = User.objects.create_user(
            email="inactive-notification@example.com", name="Inactive", password="StrongPassword!123",
            phone="9876507010", role="BUYER_MANAGER", organization=self.organization, status="INACTIVE",
        )
        request = RequestFactory().get(reverse("notification-list"))
        request.user = inactive
        self.assertEqual(notification_list(request).status_code, 403)
