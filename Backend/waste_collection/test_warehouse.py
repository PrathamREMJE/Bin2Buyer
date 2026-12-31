from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier, Event
from time import monotonic
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection, connections
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from io import BytesIO

from inventory.models import Inventory
from materials.models import Material, MaterialRate
from .forms import WarehouseRejectionForm
from .models import Collection, PickupRequest, SellerPayment
from .services import (
    WAREHOUSE_APPROVED,
    WAREHOUSE_INELIGIBLE,
    WAREHOUSE_INVALID,
    WAREHOUSE_REJECTED,
    WAREHOUSE_STALE,
    WAREHOUSE_UNAUTHORIZED,
    approve_warehouse_collection,
    reject_warehouse_collection,
)


User = get_user_model()
DEFAULT_RATE = object()


def _test_image(name):
    output = BytesIO()
    Image.new("RGB", (12, 12), color="blue").save(output, format="JPEG")
    return SimpleUploadedFile(name, output.getvalue(), content_type="image/jpeg")


class WarehouseWorkflowBase:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media_dir = TemporaryDirectory()
        cls.media_override = override_settings(MEDIA_ROOT=cls.media_dir.name)
        cls.media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls.media_override.disable()
        cls.media_dir.cleanup()
        super().tearDownClass()

    def setUp(self):
        self.seller = User.objects.create_user(
            email="warehouse-seller@example.com", name="Seller",
            password="StrongPassword!123", phone="9876500301", role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="warehouse-driver@example.com", name="Driver",
            password="StrongPassword!123", phone="9876500302", role="DRIVER",
        )
        self.material = Material.objects.create(material_name="Warehouse Test Material")
        self.rate = MaterialRate.objects.create(
            material=self.material, quality_grade="A", age_band="",
            quality_criteria="Warehouse test", purchase_rate="24.50",
            selling_rate="30.00", status="ACTIVE",
        )
        self.admin_user = self.make_user("admin", role="ADMIN", is_staff=True)
        self.grant_warehouse_permission(self.admin_user)
        self.pickup, self.collection = self.make_collection()

    def make_user(self, label, *, role, status="ACTIVE", is_staff=False, is_superuser=False):
        return User.objects.create_user(
            email=f"warehouse-{label}@example.com", name=label,
            password="StrongPassword!123", phone="9876500399", role=role,
            status=status, is_staff=is_staff, is_superuser=is_superuser,
        )

    @staticmethod
    def grant_warehouse_permission(user):
        permission = Permission.objects.get(
            content_type__app_label="waste_collection",
            codename="verify_warehouse_collection",
        )
        user.user_permissions.add(permission)

    def make_collection(self, *, material=None, rate=DEFAULT_RATE, weight="2.500", grade="A",
                        purchase_rate="24.50", total_amount="61.25",
                        collection_status="WAREHOUSE_PENDING",
                        warehouse_status="PENDING", offer_status="ACCEPTED",
                        pickup_status="COMPLETED", receipt="WAREHOUSE-RECEIPT-1"):
        material = material or self.material
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=material, estimated_weight="3.000",
            waste_photo="pickup_photos/warehouse-test.jpg",
            pickup_address="Warehouse test address", preferred_date=date.today(),
            assigned_driver=self.driver, request_status=pickup_status,
        )
        collection = Collection.objects.create(
            request=pickup, driver=self.driver, rate=self.rate if rate is DEFAULT_RATE else rate,
            actual_weight=weight, quality_grade=grade, purchase_rate=purchase_rate,
            total_amount=total_amount, seller_offer_status=offer_status,
            collection_status=collection_status,
            warehouse_verification_status=warehouse_status,
            collection_date=timezone.now(), receipt_number=receipt,
            inspection_photo=_test_image("warehouse-inspection.jpg"),
        )
        return pickup, collection

    def evidence_snapshot(self, pickup, collection):
        pickup.refresh_from_db()
        collection.refresh_from_db()
        return (
            collection.actual_weight,
            collection.quality_grade,
            collection.purchase_rate,
            collection.total_amount,
            collection.rejection_reason,
            collection.rate_id,
            collection.collection_date,
            collection.receipt_number,
            collection.inspection_photo.name,
            pickup.seller_id,
            pickup.material_id,
            pickup.waste_photo.name,
            pickup.pickup_address,
            pickup.request_status,
        )


class WarehouseServiceTests(WarehouseWorkflowBase, TestCase):
    def test_approval_creates_one_inventory_from_persisted_collection_values_and_audits(self):
        before = self.evidence_snapshot(self.pickup, self.collection)

        result = approve_warehouse_collection(self.collection.pk, self.admin_user.pk)

        self.assertEqual(result.outcome, WAREHOUSE_APPROVED)
        self.collection.refresh_from_db()
        inventory = Inventory.objects.get(collection=self.collection)
        self.assertEqual(Inventory.objects.count(), 1)
        self.assertEqual(inventory.collection_id, self.collection.pk)
        self.assertEqual(inventory.rate_id, self.rate.pk)
        self.assertEqual(inventory.available_quantity, Decimal("2.500"))
        self.assertEqual(self.collection.warehouse_verification_status, "VERIFIED")
        self.assertEqual(self.collection.collection_status, "COMPLETED")
        self.assertEqual(self.collection.warehouse_reviewed_by_id, self.admin_user.pk)
        self.assertIsNotNone(self.collection.warehouse_reviewed_at)
        self.assertEqual(self.collection.warehouse_rejection_reason, "")
        self.assertEqual(self.evidence_snapshot(self.pickup, self.collection), before)
        self.assertEqual(self.pickup.request_status, "COMPLETED")

    def test_rejection_trims_reason_audits_and_does_not_create_inventory(self):
        before = self.evidence_snapshot(self.pickup, self.collection)

        result = reject_warehouse_collection(
            self.collection.pk, self.admin_user.pk, "  Weight does not match receipt.  "
        )

        self.assertEqual(result.outcome, WAREHOUSE_REJECTED)
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.warehouse_verification_status, "REJECTED")
        self.assertEqual(self.collection.collection_status, "REJECTED")
        self.assertEqual(self.collection.warehouse_rejection_reason, "Weight does not match receipt.")
        self.assertEqual(self.collection.warehouse_reviewed_by_id, self.admin_user.pk)
        self.assertIsNotNone(self.collection.warehouse_reviewed_at)
        self.assertEqual(Inventory.objects.count(), 0)
        self.assertEqual(self.evidence_snapshot(self.pickup, self.collection), before)

    def test_invalid_rejection_reason_is_rejected(self):
        self.assertEqual(
            reject_warehouse_collection(self.collection.pk, self.admin_user.pk, "  ").outcome,
            WAREHOUSE_INVALID,
        )
        self.assertEqual(
            reject_warehouse_collection(self.collection.pk, self.admin_user.pk, None).outcome,
            WAREHOUSE_INVALID,
        )
        form = WarehouseRejectionForm({"rejection_reason": "  "})
        self.assertFalse(form.is_valid())
        self.assertEqual(Inventory.objects.count(), 0)

    def test_authorization_requires_active_staff_admin_and_explicit_permission(self):
        users = [
            self.make_user("inactive-admin", role="ADMIN", status="INACTIVE", is_staff=True),
            self.make_user("nonstaff-admin", role="ADMIN"),
            self.make_user("unpermitted-admin", role="ADMIN", is_staff=True),
            self.make_user("unauthorized-driver", role="DRIVER", is_staff=True),
            self.make_user("unauthorized-seller", role="SELLER", is_staff=True),
            self.make_user("buyer-admin", role="BUYER_ADMIN", is_staff=True),
            self.make_user("buyer-manager", role="BUYER_MANAGER", is_staff=True),
            self.make_user("wrong-role-superuser", role="BUYER_ADMIN", is_staff=True, is_superuser=True),
        ]
        for index, user in enumerate(users):
            with self.subTest(user=user.email):
                pickup, collection = self.make_collection(receipt=f"WAREHOUSE-DENIED-{index}")
                result = approve_warehouse_collection(collection.pk, user.pk)
                self.assertEqual(result.outcome, WAREHOUSE_UNAUTHORIZED)
                collection.refresh_from_db()
                self.assertEqual(collection.warehouse_verification_status, "PENDING")
                self.assertFalse(Inventory.objects.filter(collection=collection).exists())

    def test_decision_requires_exact_pending_state(self):
        state_variants = (
            {"collection_status": "COMPLETED"},
            {"warehouse_status": "VERIFIED"},
            {"warehouse_status": "REJECTED"},
            {"offer_status": "PENDING"},
            {"pickup_status": "IN_PROGRESS"},
        )
        for index, states in enumerate(state_variants):
            with self.subTest(states=states):
                _pickup, collection = self.make_collection(
                    receipt=f"WAREHOUSE-STALE-{index}", **states
                )
                self.assertEqual(
                    approve_warehouse_collection(collection.pk, self.admin_user.pk).outcome,
                    WAREHOUSE_STALE,
                )
                self.assertEqual(Inventory.objects.count(), 0)

    def test_missing_rate_and_invalid_weight_or_financial_snapshot_block_approval(self):
        invalid_values = (
            {"rate": None},
            {"weight": None},
            {"weight": "0.000"},
            {"weight": "-1.000"},
            {"purchase_rate": None},
            {"purchase_rate": "0.00", "total_amount": "0.00"},
            {"total_amount": None},
            {"total_amount": "99.00"},
        )
        for index, values in enumerate(invalid_values):
            with self.subTest(values=values):
                _pickup, collection = self.make_collection(
                    receipt=f"WAREHOUSE-INVALID-{index}", **values
                )
                self.assertEqual(
                    approve_warehouse_collection(collection.pk, self.admin_user.pk).outcome,
                    WAREHOUSE_INELIGIBLE,
                )
                collection.refresh_from_db()
                self.assertEqual(collection.warehouse_verification_status, "PENDING")
                self.assertFalse(Inventory.objects.filter(collection=collection).exists())

    def test_material_and_quality_must_match_persisted_rate(self):
        other_material = Material.objects.create(material_name="Other Warehouse Material")
        other_material_rate = MaterialRate.objects.create(
            material=other_material, quality_grade="A", age_band="",
            quality_criteria="Mismatched material", purchase_rate="24.50",
            selling_rate="30.00", status="ACTIVE",
        )
        grade_rate = MaterialRate.objects.create(
            material=self.material, quality_grade="B", age_band="",
            quality_criteria="Mismatched grade", purchase_rate="24.50",
            selling_rate="30.00", status="ACTIVE",
        )
        cases = (
            ("different material", self.material, other_material_rate, "A"),
            ("different grade", self.material, grade_rate, "A"),
        )
        for index, (label, material, rate, grade) in enumerate(cases):
            with self.subTest(case=label):
                _pickup, collection = self.make_collection(
                    material=material,
                    rate=rate,
                    grade=grade,
                    receipt=f"WAREHOUSE-MISMATCH-{index}",
                )
                self.assertEqual(
                    approve_warehouse_collection(collection.pk, self.admin_user.pk).outcome,
                    WAREHOUSE_INELIGIBLE,
                )

    def test_unknown_collection_and_repeated_decisions_are_safe(self):
        self.assertEqual(
            approve_warehouse_collection(999999, self.admin_user.pk).outcome,
            "not_found",
        )
        self.assertEqual(approve_warehouse_collection(self.collection.pk, self.admin_user.pk).outcome, WAREHOUSE_APPROVED)
        self.assertEqual(approve_warehouse_collection(self.collection.pk, self.admin_user.pk).outcome, WAREHOUSE_STALE)
        self.assertEqual(reject_warehouse_collection(self.collection.pk, self.admin_user.pk, "late").outcome, WAREHOUSE_STALE)
        self.assertEqual(Inventory.objects.filter(collection=self.collection).count(), 1)

    def test_multiple_collection_batches_can_share_rate(self):
        _pickup, second_collection = self.make_collection(receipt="WAREHOUSE-SHARED-RATE-2")
        self.assertEqual(approve_warehouse_collection(self.collection.pk, self.admin_user.pk).outcome, WAREHOUSE_APPROVED)
        self.assertEqual(approve_warehouse_collection(second_collection.pk, self.admin_user.pk).outcome, WAREHOUSE_APPROVED)
        self.assertEqual(Inventory.objects.filter(rate=self.rate).count(), 2)

    def test_payment_states_do_not_block_or_change_warehouse_decisions(self):
        for index, payment_status in enumerate(("PENDING_SELLER_CONFIRMATION", "PAID", "FAILED")):
            with self.subTest(payment_status=payment_status):
                pickup, collection = self.make_collection(receipt=f"WAREHOUSE-PAY-{index}")
                payment = SellerPayment.objects.create(
                    collection=collection, seller=pickup.seller,
                    amount="61.25", payment_method="CASH",
                    payment_status=payment_status,
                    payment_date=timezone.now() if payment_status == "PAID" else None,
                    remarks="existing payment note",
                )
                payment.refresh_from_db()
                before = (payment.amount, payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at, payment.remarks)
                self.assertEqual(collection.warehouse_verification_status, "PENDING")
                self.assertEqual(approve_warehouse_collection(collection.pk, self.admin_user.pk).outcome, WAREHOUSE_APPROVED)
                payment.refresh_from_db()
                self.assertEqual((payment.amount, payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at, payment.remarks), before)
                self.assertEqual(Inventory.objects.filter(collection=collection).count(), 1)

    def test_rejection_does_not_change_payment(self):
        payment = SellerPayment.objects.create(
            collection=self.collection, seller=self.seller, amount="61.25",
            payment_method="UPI", transaction_reference="pay-ref", payment_status="PAID",
            payment_date=timezone.now(), remarks="keep this",
        )
        payment.refresh_from_db()
        before = (payment.amount, payment.payment_method, payment.transaction_reference, payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at, payment.remarks)
        self.assertEqual(reject_warehouse_collection(self.collection.pk, self.admin_user.pk, "Rejected evidence").outcome, WAREHOUSE_REJECTED)
        payment.refresh_from_db()
        self.assertEqual((payment.amount, payment.payment_method, payment.transaction_reference, payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at, payment.remarks), before)

    def test_inventory_failure_rolls_back_decision(self):
        from unittest.mock import patch
        from django.db import IntegrityError

        with patch("waste_collection.services.Inventory.objects.create", side_effect=IntegrityError("inventory write failed")):
            with self.assertRaises(IntegrityError):
                approve_warehouse_collection(self.collection.pk, self.admin_user.pk)
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.warehouse_verification_status, "PENDING")
        self.assertEqual(self.collection.collection_status, "WAREHOUSE_PENDING")
        self.assertFalse(Inventory.objects.filter(collection=self.collection).exists())


class WarehouseAdminTests(WarehouseWorkflowBase, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin_user)
        self.client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = self.client.cookies[
            settings.SESSION_COOKIE_NAME
        ].value
        self.queue_url = reverse("admin:waste_collection_collection_warehouse_queue")
        self.review_url = reverse(
            "admin:waste_collection_collection_warehouse_review", args=[self.collection.pk]
        )

    def test_authorized_admin_sees_queue_and_collection_evidence(self):
        response = self.client.get(self.queue_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Warehouse Test Material")
        self.assertContains(response, self.seller.email)
        self.assertContains(response, "WAREHOUSE-RECEIPT-1")
        review = self.client.get(self.review_url)
        self.assertEqual(review.status_code, 200)
        self.assertContains(review, "Pickup photo")
        self.assertContains(review, "Inspection photo")
        self.assertContains(review, "Purchase rate")
        self.assertContains(review, "Total offer amount")
        self.assertContains(review, "csrfmiddlewaretoken")

    def test_queue_link_only_appears_for_authorized_admin(self):
        view_permission = Permission.objects.get(
            content_type__app_label="waste_collection", codename="view_collection"
        )
        self.admin_user.user_permissions.add(view_permission)
        response = self.client.get(reverse("admin:waste_collection_collection_changelist"))
        self.assertContains(response, self.queue_url)
        warehouse_permission = Permission.objects.get(
            content_type__app_label="waste_collection",
            codename="verify_warehouse_collection",
        )
        self.admin_user.user_permissions.remove(warehouse_permission)
        response = self.client.get(reverse("admin:waste_collection_collection_changelist"))
        self.assertNotContains(response, self.queue_url)

    def test_unauthorized_staff_cannot_access_queue_or_review(self):
        unauthorized = self.make_user("admin-no-permission", role="ADMIN", is_staff=True)
        self.client.force_login(unauthorized)
        self.client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = self.client.cookies[
            settings.SESSION_COOKIE_NAME
        ].value
        self.assertEqual(self.client.get(self.queue_url).status_code, 403)
        self.assertEqual(self.client.get(self.review_url).status_code, 403)

    def test_review_post_approves_and_get_never_changes_state(self):
        response = self.client.get(self.review_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.collection.warehouse_verification_status, "PENDING")
        response = self.client.post(self.review_url, {"action": "approve"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.warehouse_verification_status, "VERIFIED")
        self.assertEqual(Inventory.objects.filter(collection=self.collection).count(), 1)

    def test_review_post_rejects_with_trimmed_reason_and_requires_reason(self):
        response = self.client.post(self.review_url, {"action": "reject", "rejection_reason": "  "})
        self.assertEqual(response.status_code, 200)
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.warehouse_verification_status, "PENDING")
        self.assertEqual(Inventory.objects.count(), 0)
        response = self.client.post(
            self.review_url,
            {"action": "reject", "rejection_reason": "  Evidence mismatch  "},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.warehouse_verification_status, "REJECTED")
        self.assertEqual(self.collection.warehouse_rejection_reason, "Evidence mismatch")

    def test_review_rejects_unsupported_method_and_readonly_evidence(self):
        self.assertEqual(self.client.put(self.review_url).status_code, 405)
        collection_admin = admin.site._registry[Collection]
        readonly_fields = collection_admin.readonly_fields
        for name in (
            "actual_weight", "quality_grade", "rate", "purchase_rate", "total_amount",
            "inspection_photo", "collection_date", "receipt_number",
            "warehouse_verification_status", "warehouse_reviewed_by", "warehouse_reviewed_at",
        ):
            with self.subTest(field=name):
                self.assertIn(name, readonly_fields)

    def test_inventory_admin_cannot_bypass_warehouse_approval(self):
        inventory_admin = admin.site._registry[Inventory]
        request = RequestFactory().get(reverse("admin:inventory_inventory_changelist"))
        request.user = self.admin_user
        self.assertFalse(inventory_admin.has_add_permission(request))
        self.assertFalse(inventory_admin.has_delete_permission(request))
        self.assertEqual(
            set(inventory_admin.readonly_fields),
            {field.name for field in Inventory._meta.fields},
        )

    def test_review_post_requires_csrf_token(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin_user)
        csrf_client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = csrf_client.cookies[
            settings.SESSION_COOKIE_NAME
        ].value
        response = csrf_client.post(self.review_url, {"action": "approve"})
        self.assertEqual(response.status_code, 403)
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.warehouse_verification_status, "PENDING")
        self.assertEqual(Inventory.objects.count(), 0)

    def test_unauthorized_roles_cannot_use_review_interface(self):
        users = (
            self.make_user("role-driver", role="DRIVER", is_staff=True),
            self.make_user("role-seller", role="SELLER", is_staff=True),
            self.make_user("role-buyer-admin", role="BUYER_ADMIN", is_staff=True),
            self.make_user("role-buyer-manager", role="BUYER_MANAGER", is_staff=True),
            self.make_user("role-inactive-admin", role="ADMIN", status="INACTIVE", is_staff=True),
            self.make_user("role-nonstaff-admin", role="ADMIN"),
            self.make_user("role-wrong-superuser", role="BUYER_MANAGER", is_staff=True, is_superuser=True),
        )
        for user in users:
            with self.subTest(user=user.email):
                self.client.force_login(user)
                self.client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = self.client.cookies[
                    settings.SESSION_COOKIE_NAME
                ].value
                response = self.client.get(self.queue_url)
                self.assertIn(response.status_code, (302, 403))
                self.assertEqual(self.collection.warehouse_verification_status, "PENDING")


class WarehouseConcurrencyTests(WarehouseWorkflowBase, TransactionTestCase):
    reset_sequences = True

    def _run_simultaneous(self, second_decision):
        if connection.vendor != "postgresql":
            self.skipTest("warehouse row-lock concurrency requires PostgreSQL")

        barrier = Barrier(2)
        cleaned = [Event(), Event()]

        def run(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                if index == 0:
                    return approve_warehouse_collection(self.collection.pk, self.admin_user.pk)
                if second_decision == "APPROVE":
                    return approve_warehouse_collection(self.collection.pk, self.admin_user.pk)
                return reject_warehouse_collection(self.collection.pk, self.admin_user.pk, "Concurrent rejection")
            finally:
                connections.close_all()
                cleaned[index].set()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run, index) for index in range(2)]
            results = [future.result(timeout=30) for future in futures]
        deadline = monotonic() + 5
        while not all(event.is_set() for event in cleaned) and monotonic() < deadline:
            Event().wait(0.01)
        self.assertTrue(all(event.is_set() for event in cleaned))
        return results

    def test_two_simultaneous_approvals_create_exactly_one_inventory(self):
        results = self._run_simultaneous("APPROVE")
        outcomes = [result.outcome for result in results]
        self.assertEqual(outcomes.count(WAREHOUSE_APPROVED), 1)
        self.assertEqual(outcomes.count(WAREHOUSE_STALE), 1)
        self.assertEqual(Inventory.objects.filter(collection=self.collection).count(), 1)

    def test_simultaneous_approval_and_rejection_have_one_terminal_winner(self):
        results = self._run_simultaneous("REJECT")
        outcomes = [result.outcome for result in results]
        self.assertEqual(sum(outcome in (WAREHOUSE_APPROVED, WAREHOUSE_REJECTED) for outcome in outcomes), 1)
        self.assertEqual(outcomes.count(WAREHOUSE_STALE), 1)
        self.collection.refresh_from_db()
        if self.collection.warehouse_verification_status == "VERIFIED":
            self.assertEqual(self.collection.collection_status, "COMPLETED")
            self.assertEqual(Inventory.objects.filter(collection=self.collection).count(), 1)
        else:
            self.assertEqual(self.collection.warehouse_verification_status, "REJECTED")
            self.assertEqual(self.collection.collection_status, "REJECTED")
            self.assertEqual(Inventory.objects.filter(collection=self.collection).count(), 0)
