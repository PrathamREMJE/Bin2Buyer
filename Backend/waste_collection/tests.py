from datetime import date, timedelta
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic
from tempfile import TemporaryDirectory
from decimal import Decimal

from django.conf import settings
from django.contrib import admin
from django.contrib.messages import get_messages
from django.contrib.auth.models import Permission
from django.contrib.auth import get_user_model
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from django.urls import reverse
from PIL import Image
from unittest.mock import patch

from materials.models import Material, MaterialRate
from inventory.models import Inventory
from organizations.models import BuyerOrganization
from orders.services import eligible_catalogue
from .admin import InspectionResolutionFilter
from .forms import MAX_WASTE_PHOTO_SIZE, SellerPaymentForm
from .models import Collection, PickupRequest, SellerPayment
from .services import (
    OFFER_AMBIGUOUS_RATE,
    OFFER_AMOUNT_OVERFLOW,
    OFFER_GENERATED,
    OFFER_INELIGIBLE,
    OFFER_MISSING_RATE,
    OFFER_REJECTED_GRADE,
    OfferGenerationResult,
    COLLECTION_CONFIRMATION_CONFIRMED,
    COLLECTION_CONFIRMATION_NOT_FOUND,
    COLLECTION_CONFIRMATION_STALE,
    OFFER_DECISION_DECLINED,
    OFFER_DECISION_STALE,
    confirm_physical_collection,
    decide_seller_offer,
    generate_seller_offer,
    record_seller_payment,
    verify_seller_payment,
    accept_pickup_request,
    confirm_seller_payment_received,
    approve_warehouse_collection,
    reconcile_paid_collection_inventory,
    dispute_seller_payment,
    PICKUP_ASSIGNMENT_OK,
    PICKUP_ASSIGNMENT_DUPLICATE,
    PICKUP_ASSIGNMENT_UNAUTHORIZED,
    SELLER_PAYMENT_CONFIRMED,
    SELLER_PAYMENT_DISPUTED,
    SELLER_PAYMENT_RECORDED,
    SELLER_PAYMENT_DUPLICATE,
    SELLER_PAYMENT_INELIGIBLE,
    SELLER_PAYMENT_NOT_FOUND,
    SELLER_PAYMENT_STALE,
    SELLER_PAYMENT_VERIFIED_PAID,
    SELLER_PAYMENT_VERIFIED_FAILED,
    SELLER_PAYMENT_VERIFY_UNAUTHORIZED,
    SELLER_PAYMENT_VERIFY_STALE,
    SellerPaymentVerificationResult,
)


User = get_user_model()


def image_upload(name="waste.jpg", color="green", size=(20, 20)):
    output = BytesIO()
    Image.new("RGB", size, color=color).save(output, format="JPEG")
    return SimpleUploadedFile(name, output.getvalue(), content_type="image/jpeg")


class SellerPickupWorkflowTests(TestCase):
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
            email="seller@example.com", name="Seller One", password="StrongPassword!123",
            phone="9876543210", role="SELLER",
        )
        self.other_seller = User.objects.create_user(
            email="other@example.com", name="Seller Two", password="StrongPassword!123",
            phone="9876543211", role="SELLER",
        )
        self.material = Material.objects.create(material_name="Paper", status="ACTIVE")
        self.inactive_material = Material.objects.create(material_name="Old Plastic", status="INACTIVE")
        self.client.force_login(self.seller)
        self.valid_data = {
            "material": self.material.pk,
            "estimated_weight": "12.500",
            "pickup_address": "14 Market Road, Pune",
            "preferred_date": (date.today() + timedelta(days=1)).isoformat(),
            "preferred_time": "10:30",
            "workers_required": "2",
            "instructions": "Call on arrival.",
        }

    def post_request(self, data=None, photo=None):
        payload = dict(self.valid_data)
        if data:
            payload.update(data)
        payload["waste_photo"] = photo if photo is not None else image_upload()
        return self.client.post(reverse("seller_pickup_create"), payload)

    def test_anonymous_users_are_redirected_from_all_pickup_pages(self):
        self.client.logout()
        urls = [
            reverse("seller_pickup_create"),
            reverse("seller_pickup_list"),
            reverse("seller_pickup_detail", args=[1]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("login"), response["Location"])

    def test_seller_can_open_create_form(self):
        response = self.client.get(reverse("seller_pickup_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Create Pickup Request")
        self.assertContains(response, "Paper")
        self.assertNotContains(response, "Old Plastic")

    def test_seller_can_create_valid_request(self):
        response = self.post_request()
        pickup = PickupRequest.objects.get()
        self.assertRedirects(response, reverse("seller_pickup_detail", args=[pickup.request_id]))
        self.assertEqual(pickup.seller, self.seller)
        self.assertEqual(pickup.material, self.material)
        self.assertTrue(pickup.waste_photo.name.startswith("pickup_photos/"))
        self.assertEqual(pickup.request_status, "PENDING")

    def test_missing_photo_is_rejected(self):
        payload = dict(self.valid_data)
        response = self.client.post(reverse("seller_pickup_create"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Upload a photo of the waste.")
        self.assertEqual(PickupRequest.objects.count(), 0)

    def test_invalid_image_content_is_rejected(self):
        response = self.post_request(photo=SimpleUploadedFile("fake.jpg", b"not an image", content_type="image/jpeg"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Upload a valid image")
        self.assertEqual(PickupRequest.objects.count(), 0)

    def test_oversized_photo_is_rejected(self):
        response = self.post_request(photo=SimpleUploadedFile(
            "large.jpg", b"x" * (MAX_WASTE_PHOTO_SIZE + 1), content_type="image/jpeg",
        ))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Image must be 5 MB or smaller.")
        self.assertEqual(PickupRequest.objects.count(), 0)

    def test_zero_and_negative_weight_are_rejected(self):
        for value in ("0", "-1"):
            with self.subTest(value=value):
                response = self.post_request({"estimated_weight": value})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Estimated weight must be greater than zero.")
                self.assertEqual(PickupRequest.objects.count(), 0)

    def test_invalid_worker_counts_are_rejected(self):
        for value in ("0", "-2", "many"):
            with self.subTest(value=value):
                response = self.post_request({"workers_required": value})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors["workers_required"])
                self.assertEqual(PickupRequest.objects.count(), 0)

    def test_past_preferred_date_is_rejected(self):
        response = self.post_request({"preferred_date": (date.today() - timedelta(days=1)).isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Preferred date cannot be in the past.")
        self.assertEqual(PickupRequest.objects.count(), 0)

    def test_inactive_material_is_rejected(self):
        response = self.post_request({"material": self.inactive_material.pk})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors["material"])
        self.assertEqual(PickupRequest.objects.count(), 0)

    def test_empty_address_is_rejected(self):
        response = self.post_request({"pickup_address": "   "})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pickup address cannot be empty.")

    def test_seller_sees_only_own_requests(self):
        own = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("own.jpg"), pickup_address="Own address",
            preferred_date=date.today(),
        )
        other = PickupRequest.objects.create(
            seller=self.other_seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("other.jpg"), pickup_address="Private address",
            preferred_date=date.today(),
        )
        response = self.client.get(reverse("seller_pickup_list"))
        self.assertContains(response, f"Request #{own.request_id}")
        self.assertNotContains(response, f"Request #{other.request_id}")
        self.assertNotContains(response, "Private address")

    def test_seller_can_view_own_detail_but_not_another_sellers(self):
        own = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("own-detail.jpg"), pickup_address="Own address",
            preferred_date=date.today(),
        )
        foreign = PickupRequest.objects.create(
            seller=self.other_seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("private-detail.jpg"), pickup_address="Private address",
            preferred_date=date.today(),
        )
        response = self.client.get(reverse("seller_pickup_detail", args=[own.request_id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Own address")
        foreign_response = self.client.get(reverse("seller_pickup_detail", args=[foreign.request_id]))
        self.assertEqual(foreign_response.status_code, 404)
        self.assertNotIn(b"Private address", foreign_response.content)

    def test_seller_can_update_photo_on_own_pending_pickup(self):
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("old-photo.jpg"), pickup_address="Own address",
            preferred_date=date.today(), request_status="PENDING",
        )
        response = self.client.post(
            reverse("seller_pickup_photo", args=[pickup.request_id]),
            {"waste_photo": image_upload("new-photo.jpg", color="blue")},
        )
        pickup.refresh_from_db()
        self.assertRedirects(response, reverse("seller_pickup_detail", args=[pickup.request_id]))
        self.assertTrue(pickup.waste_photo.name.startswith("pickup_photos/"))
        self.assertNotEqual(pickup.waste_photo.name, "pickup_photos/old-photo.jpg")
        with Image.open(pickup.waste_photo.path) as saved_photo:
            self.assertEqual(saved_photo.getpixel((0, 0)), (0, 0, 254))

    def test_invalid_photo_upload_is_rejected_and_old_photo_remains(self):
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("preserved-invalid.jpg"), pickup_address="Own address",
            preferred_date=date.today(), request_status="PENDING",
        )
        old_photo_name = pickup.waste_photo.name
        response = self.client.post(
            reverse("seller_pickup_photo", args=[pickup.request_id]),
            {"waste_photo": SimpleUploadedFile("invalid.jpg", b"not an image", content_type="image/jpeg")},
        )
        pickup.refresh_from_db()
        self.assertRedirects(response, reverse("seller_pickup_detail", args=[pickup.request_id]))
        self.assertEqual(pickup.waste_photo.name, old_photo_name)
        self.assertTrue(pickup.waste_photo.storage.exists(old_photo_name))

    def test_oversized_photo_upload_is_rejected_and_old_photo_remains(self):
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("preserved-large.jpg"), pickup_address="Own address",
            preferred_date=date.today(), request_status="PENDING",
        )
        old_photo_name = pickup.waste_photo.name
        response = self.client.post(
            reverse("seller_pickup_photo", args=[pickup.request_id]),
            {"waste_photo": SimpleUploadedFile(
                "large.jpg", b"x" * (MAX_WASTE_PHOTO_SIZE + 1), content_type="image/jpeg",
            )},
        )
        pickup.refresh_from_db()
        self.assertRedirects(response, reverse("seller_pickup_detail", args=[pickup.request_id]))
        self.assertEqual(pickup.waste_photo.name, old_photo_name)
        self.assertTrue(pickup.waste_photo.storage.exists(old_photo_name))

    def test_seller_cannot_update_another_sellers_pickup_photo(self):
        pickup = PickupRequest.objects.create(
            seller=self.other_seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("foreign-photo.jpg"), pickup_address="Other address",
            preferred_date=date.today(), request_status="PENDING",
        )
        old_photo_name = pickup.waste_photo.name
        response = self.client.post(
            reverse("seller_pickup_photo", args=[pickup.request_id]),
            {"waste_photo": image_upload("foreign-new.jpg")},
        )
        pickup.refresh_from_db()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(pickup.waste_photo.name, old_photo_name)

    def test_non_seller_role_cannot_update_pickup_photo(self):
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("role-photo.jpg"), pickup_address="Own address",
            preferred_date=date.today(), request_status="PENDING",
        )
        old_photo_name = pickup.waste_photo.name
        driver = User.objects.create_user(
            email="photo-driver@example.com", name="Driver", password="StrongPassword!123",
            phone="9876500999", role="DRIVER",
        )
        self.client.force_login(driver)
        response = self.client.post(
            reverse("seller_pickup_photo", args=[pickup.request_id]),
            {"waste_photo": image_upload("role-new.jpg")},
        )
        pickup.refresh_from_db()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(pickup.waste_photo.name, old_photo_name)

    def test_photo_cannot_be_updated_after_pickup_leaves_pending_status(self):
        for status in ("ASSIGNED", "IN_PROGRESS", "COMPLETED"):
            with self.subTest(status=status):
                pickup = PickupRequest.objects.create(
                    seller=self.seller, material=self.material, estimated_weight=1,
                    waste_photo=image_upload(f"{status.lower()}-photo.jpg"), pickup_address="Own address",
                    preferred_date=date.today(), request_status=status,
                )
                old_photo_name = pickup.waste_photo.name
                response = self.client.post(
                    reverse("seller_pickup_photo", args=[pickup.request_id]),
                    {"waste_photo": image_upload(f"{status.lower()}-new.jpg")},
                )
                pickup.refresh_from_db()
                self.assertRedirects(response, reverse("seller_pickup_detail", args=[pickup.request_id]))
                self.assertEqual(pickup.waste_photo.name, old_photo_name)

    def test_photo_endpoint_rejects_get_requests(self):
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("get-photo.jpg"), pickup_address="Own address",
            preferred_date=date.today(), request_status="PENDING",
        )
        response = self.client.get(reverse("seller_pickup_photo", args=[pickup.request_id]))
        self.assertEqual(response.status_code, 405)

    def test_anonymous_user_is_redirected_from_photo_endpoint(self):
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("anonymous-photo.jpg"), pickup_address="Own address",
            preferred_date=date.today(), request_status="PENDING",
        )
        self.client.logout()
        response = self.client.post(
            reverse("seller_pickup_photo", args=[pickup.request_id]),
            {"waste_photo": image_upload("anonymous-new.jpg")},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_non_seller_roles_cannot_use_pickup_workflow_or_seller_dashboard(self):
        admin = User.objects.create_superuser(
            email="admin@example.com", name="Admin", password="StrongPassword!123", phone="9876543212",
        )
        buyer_admin = User.objects.create_user(
            email="buyer-admin@example.com", name="Buyer Admin", password="StrongPassword!123",
            phone="9876543213", role="BUYER_ADMIN",
        )
        buyer_manager = User.objects.create_user(
            email="buyer-manager@example.com", name="Buyer Manager", password="StrongPassword!123",
            phone="9876543214", role="BUYER_MANAGER",
        )
        driver = User.objects.create_user(
            email="driver@example.com", name="Driver", password="StrongPassword!123",
            phone="9876543215", role="DRIVER",
        )
        for user in (admin, buyer_admin, buyer_manager, driver):
            self.client.force_login(user)
            for name in ("seller_pickup_create", "seller_pickup_list", "seller-dashboard"):
                with self.subTest(user=user.role, route=name):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_dashboard_displays_real_request_counts(self):
        PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("pending.jpg"), pickup_address="A",
            preferred_date=date.today(), request_status="PENDING",
        )
        PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("completed.jpg"), pickup_address="B",
            preferred_date=date.today(), request_status="COMPLETED",
        )
        PickupRequest.objects.create(
            seller=self.other_seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("other-count.jpg"), pickup_address="C",
            preferred_date=date.today(), request_status="PENDING",
        )
        response = self.client.get(reverse("seller-dashboard"))
        self.assertEqual(response.context["total_requests"], 2)
        self.assertEqual(response.context["pending_requests"], 1)
        self.assertEqual(response.context["completed_requests"], 1)
        self.assertContains(response, "Create Pickup Request")
        self.assertContains(response, "My Pickup Requests")

    def test_dashboard_formats_received_and_pending_rupee_amounts_as_utf8(self):
        driver = User.objects.create_user(
            email="seller-dashboard-payment-driver@example.com", name="Payment Driver",
            password="StrongPassword!123", phone="9876543218", role="DRIVER",
        )
        for suffix, amount, payment_status in (
            ("paid", "1500.00", "PAID"),
            ("pending", "500.00", "PENDING_SELLER_CONFIRMATION"),
        ):
            pickup = PickupRequest.objects.create(
                seller=self.seller, material=self.material, estimated_weight="1.000",
                waste_photo=f"pickup_photos/dashboard-{suffix}.jpg",
                pickup_address="Seller dashboard test address", preferred_date=date.today(),
                request_status="COMPLETED",
            )
            collection = Collection.objects.create(request=pickup, driver=driver)
            SellerPayment.objects.create(
                collection=collection, seller=self.seller, amount=amount,
                payment_method="CASH", payment_status=payment_status,
            )

        response = self.client.get(reverse("seller-dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.charset.lower(), "utf-8")
        self.assertContains(response, "₹1,500.00")
        self.assertContains(response, "₹500.00")

    def test_inspection_details_appear_only_for_real_related_collection(self):
        pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight=1,
            waste_photo=image_upload("inspection-base.jpg"), pickup_address="A",
            preferred_date=date.today(),
        )
        response = self.client.get(reverse("seller_pickup_detail", args=[pickup.request_id]))
        self.assertNotContains(response, "Inspection and Offer Information")

        driver = User.objects.create_user(
            email="collection-driver@example.com", name="Driver", password="StrongPassword!123",
            phone="9876543216", role="DRIVER",
        )
        Collection.objects.create(
            request=pickup, driver=driver, actual_weight="0.875", quality_grade="A",
            purchase_rate="24.50", total_amount="21.44",
        )
        response = self.client.get(reverse("seller_pickup_detail", args=[pickup.request_id]))
        self.assertContains(response, "Seller Offer")
        self.assertContains(response, "0.875 kg")
        self.assertContains(response, "24.50")
        self.assertContains(response, "21.44")


class SellerOfferDecisionTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email="offer-seller@example.com", name="Offer Seller", password="StrongPassword!123",
            phone="9876543210", role="SELLER",
        )
        self.other_seller = User.objects.create_user(
            email="offer-other@example.com", name="Other Seller", password="StrongPassword!123",
            phone="9876543211", role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="offer-driver@example.com", name="Offer Driver", password="StrongPassword!123",
            phone="9876543212", role="DRIVER",
        )
        self.material = Material.objects.create(material_name="Offer Material")
        self.rate = MaterialRate.objects.create(
            material=self.material, quality_grade="A", age_band="", quality_criteria="Grade A",
            purchase_rate="24.50", selling_rate="30.00", status="ACTIVE",
        )
        self.pickup = self.make_pickup(self.seller)
        self.collection = self.make_offer(self.pickup)
        self.client.force_login(self.seller)

    def make_pickup(self, seller, **kwargs):
        values = dict(
            seller=seller, material=self.material, estimated_weight="3.000",
            waste_photo="pickup_photos/offer.jpg", pickup_address="Offer address",
            preferred_date=date.today(), request_status="IN_PROGRESS",
        )
        values.update(kwargs)
        return PickupRequest.objects.create(**values)

    def make_offer(self, pickup, **kwargs):
        values = dict(
            request=pickup, driver=self.driver, rate=self.rate, actual_weight="2.500",
            quality_grade="A", purchase_rate="24.50", total_amount="61.25",
            seller_offer_status="PENDING", collection_status="OFFER_PENDING",
        )
        values.update(kwargs)
        return Collection.objects.create(**values)

    def decision_url(self, action="accept", pickup=None):
        name = "seller_offer_accept" if action == "accept" else "seller_offer_decline"
        return reverse(name, args=[(pickup or self.pickup).request_id])

    def test_seller_accepts_own_offer_and_pickup_remains_in_progress(self):
        response = self.client.post(self.decision_url())
        self.assertRedirects(response, reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.collection.refresh_from_db()
        self.pickup.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "ACCEPTED")
        self.assertEqual(self.collection.collection_status, "ACCEPTED")
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_offer_actions_are_themed_aligned_and_confirm_before_submit(self):
        response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "sp-offer-button sp-offer-accept")
        self.assertContains(response, "sp-offer-button sp-offer-decline")
        self.assertContains(response, "Accept offer")
        self.assertContains(response, "Reject offer")
        self.assertContains(response, "window.confirm('Accept this seller offer?')")
        self.assertContains(response, "window.confirm('Decline this seller offer?')")

    def test_seller_declines_own_offer_and_pickup_becomes_rejected(self):
        response = self.client.post(self.decision_url("decline"))
        self.assertRedirects(response, reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.collection.refresh_from_db()
        self.pickup.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "DECLINED")
        self.assertEqual(self.collection.collection_status, "DECLINED")
        self.assertEqual(self.pickup.request_status, "REJECTED")

    def test_get_on_decision_endpoints_returns_405_without_state_change(self):
        for action in ("accept", "decline"):
            with self.subTest(action=action):
                response = self.client.get(self.decision_url(action))
                self.assertEqual(response.status_code, 405)
                self.collection.refresh_from_db()
                self.pickup.refresh_from_db()
                self.assertEqual(self.collection.seller_offer_status, "PENDING")
                self.assertEqual(self.collection.collection_status, "OFFER_PENDING")
                self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_csrf_rejects_offer_decision_without_valid_token(self):
        from django.test import Client

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.seller)

        response = csrf_client.post(self.decision_url("accept"))

        self.assertEqual(response.status_code, 403)
        self.collection.refresh_from_db()
        self.pickup.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "PENDING")
        self.assertEqual(self.collection.collection_status, "OFFER_PENDING")
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_other_seller_cannot_decide_offer_or_change_any_record(self):
        foreign_pickup = self.make_pickup(self.other_seller)
        foreign_collection = self.make_offer(foreign_pickup)
        response = self.client.post(self.decision_url("decline", foreign_pickup))
        self.assertEqual(response.status_code, 404)
        self.collection.refresh_from_db()
        foreign_collection.refresh_from_db()
        foreign_pickup.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "PENDING")
        self.assertEqual(foreign_collection.seller_offer_status, "PENDING")
        self.assertEqual(foreign_collection.collection_status, "OFFER_PENDING")
        self.assertEqual(foreign_pickup.request_status, "IN_PROGRESS")

    def test_unauthenticated_access_redirects_and_non_seller_is_forbidden(self):
        self.client.logout()
        response = self.client.post(self.decision_url())
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])
        driver = User.objects.get(role="DRIVER", email="offer-driver@example.com")
        self.client.force_login(driver)
        self.assertEqual(self.client.post(self.decision_url()).status_code, 403)
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "PENDING")

    def test_forged_decision_fields_are_ignored(self):
        response = self.client.post(self.decision_url(), {
            "seller": self.other_seller.pk, "seller_id": self.other_seller.pk,
            "rate": "99999", "rate_id": "99999", "actual_weight": "99999",
            "quality_grade": "REJECTED", "purchase_rate": "99999", "total_amount": "0.01",
            "seller_offer_status": "DECLINED", "collection_status": "DECLINED",
            "request_status": "REJECTED", "decision": "DECLINED",
        })
        self.assertEqual(response.status_code, 302)
        self.collection.refresh_from_db()
        self.pickup.refresh_from_db()
        self.assertEqual(self.collection.rate_id, self.rate.pk)
        self.assertEqual(self.collection.actual_weight, Decimal("2.500"))
        self.assertEqual(self.collection.quality_grade, "A")
        self.assertEqual(self.collection.purchase_rate, Decimal("24.50"))
        self.assertEqual(self.collection.total_amount, Decimal("61.25"))
        self.assertEqual(self.collection.seller_offer_status, "ACCEPTED")
        self.assertEqual(self.collection.collection_status, "ACCEPTED")
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_duplicate_submission_does_not_overwrite_first_decision(self):
        self.client.post(self.decision_url("accept"))
        response = self.client.post(self.decision_url("decline"))
        self.assertEqual(response.status_code, 302)
        self.collection.refresh_from_db()
        self.pickup.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "ACCEPTED")
        self.assertEqual(self.collection.collection_status, "ACCEPTED")
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_missing_collection_is_rejected_safely(self):
        self.collection.delete()
        response = self.client.post(self.decision_url())
        self.assertEqual(response.status_code, 302)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")
        self.assertFalse(Collection.objects.filter(request=self.pickup).exists())

    def test_stale_pickup_or_collection_status_prevents_decision(self):
        for field, value in (("request_status", "ASSIGNED"),):
            with self.subTest(field=field):
                setattr(self.pickup, field, value)
                self.pickup.save(update_fields=(field,))
                self.client.post(self.decision_url())
                self.collection.refresh_from_db()
                self.assertEqual(self.collection.seller_offer_status, "PENDING")
                setattr(self.pickup, field, "IN_PROGRESS")
                self.pickup.save(update_fields=(field,))
        self.collection.collection_status = "INSPECTED"
        self.collection.save(update_fields=("collection_status",))
        self.client.post(self.decision_url("decline"))
        self.collection.refresh_from_db()
        self.pickup.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "PENDING")
        self.assertEqual(self.collection.collection_status, "INSPECTED")
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_missing_or_inconsistent_offer_data_prevents_decision(self):
        invalid_values = (
            {"rate": None}, {"purchase_rate": None}, {"total_amount": None},
            {"actual_weight": None}, {"actual_weight": "0"},
            {"quality_grade": "REJECTED"}, {"quality_grade": "Z"},
            {"total_amount": "61.24"},
        )
        for index, changes in enumerate(invalid_values):
            with self.subTest(changes=changes):
                pickup = self.make_pickup(self.seller)
                collection = self.make_offer(pickup, **changes)
                self.client.post(self.decision_url("decline", pickup))
                collection.refresh_from_db()
                pickup.refresh_from_db()
                self.assertEqual(collection.seller_offer_status, "PENDING")
                self.assertEqual(collection.collection_status, "OFFER_PENDING")
                self.assertEqual(pickup.request_status, "IN_PROGRESS")

    def test_rate_material_and_grade_must_match_offer(self):
        other_material = Material.objects.create(material_name="Other Offer Material")
        other_material_rate = MaterialRate.objects.create(
            material=other_material, quality_grade="A", age_band="", quality_criteria="Other",
            purchase_rate="24.50", selling_rate="30.00", status="INACTIVE",
        )
        grade_rate = MaterialRate.objects.create(
            material=self.material, quality_grade="B", age_band="", quality_criteria="Grade B",
            purchase_rate="24.50", selling_rate="30.00", status="INACTIVE",
        )
        for rate in (other_material_rate, grade_rate):
            with self.subTest(rate=rate.pk):
                pickup = self.make_pickup(self.seller)
                collection = self.make_offer(pickup, rate=rate)
                self.client.post(self.decision_url("accept", pickup))
                collection.refresh_from_db()
                self.assertEqual(collection.seller_offer_status, "PENDING")
                self.assertEqual(collection.collection_status, "OFFER_PENDING")

    def test_deactivated_historical_rate_remains_valid_and_snapshot_is_authoritative(self):
        self.rate.status = "INACTIVE"
        self.rate.purchase_rate = "99.00"
        self.rate.save(update_fields=("status", "purchase_rate"))
        self.client.post(self.decision_url())
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.seller_offer_status, "ACCEPTED")
        self.assertEqual(self.collection.purchase_rate, Decimal("24.50"))

    def test_own_pending_offer_detail_shows_fields_forms_csrf_and_existing_pickup_details(self):
        response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["can_decide_offer"])
        for expected in (
            f"Request #{self.pickup.pk}", "Offer Material", "Actual inspected weight",
            "2.5 kg", "A", "Purchase rate per kg", "₹24.50 / kg",
            "Total offer amount", "₹61.25", "Pending", "Offer Pending",
            "Pickup Details", "Offer address", "Estimated weight",
        ):
            with self.subTest(expected=expected):
                self.assertContains(response, expected)
        self.assertContains(response, f'action="{self.decision_url("accept")}"')
        self.assertContains(response, f'action="{self.decision_url("decline")}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"', count=3)
        self.assertNotContains(response, 'name="purchase_rate"')
        self.assertNotContains(response, 'name="actual_weight"')

    def test_decision_buttons_are_hidden_after_acceptance_or_decline(self):
        for decision in ("ACCEPTED", "DECLINED"):
            with self.subTest(decision=decision):
                self.collection.seller_offer_status = decision
                self.collection.collection_status = decision
                self.collection.save(update_fields=("seller_offer_status", "collection_status"))
                response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
                self.assertFalse(response.context["can_decide_offer"])
                self.assertContains(response, decision.title())
                self.assertNotContains(response, "Accept offer")
                self.assertNotContains(response, "Decline offer")
                self.collection.seller_offer_status = "PENDING"
                self.collection.collection_status = "OFFER_PENDING"
                self.collection.save(update_fields=("seller_offer_status", "collection_status"))

    def test_decision_buttons_are_hidden_for_rejected_or_incomplete_offers(self):
        self.collection.quality_grade = "REJECTED"
        self.collection.collection_status = "REJECTED"
        self.collection.save(update_fields=("quality_grade", "collection_status"))
        response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.assertFalse(response.context["can_decide_offer"])
        self.assertContains(response, "inspection was rejected")
        self.assertNotContains(response, "Accept offer")
        self.collection.quality_grade = "A"
        self.collection.collection_status = "OFFER_PENDING"
        self.collection.rate = None
        self.collection.save(update_fields=("quality_grade", "collection_status", "rate"))
        response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.assertFalse(response.context["can_decide_offer"])
        self.assertContains(response, "pricing information is incomplete")
        self.assertNotContains(response, "Accept offer")

    def test_missing_active_rate_is_explained_to_seller(self):
        self.collection.rate = None
        self.collection.purchase_rate = None
        self.collection.total_amount = None
        self.collection.collection_status = "INSPECTED"
        self.collection.save(
            update_fields=("rate", "purchase_rate", "total_amount", "collection_status")
        )
        self.rate.status = "INACTIVE"
        self.rate.save(update_fields=("status",))

        response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))

        self.assertContains(response, "No active purchase rate is configured for this material and grade")
        self.assertNotContains(response, "Accept offer")

    def test_decision_buttons_are_hidden_for_inconsistent_snapshot(self):
        self.collection.total_amount = "61.24"
        self.collection.save(update_fields=("total_amount",))
        response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.assertFalse(response.context["can_decide_offer"])
        self.assertContains(response, "not currently available for a decision")
        self.assertNotContains(response, "Accept offer")

    def test_other_seller_cannot_view_offer_detail(self):
        foreign_pickup = self.make_pickup(self.other_seller)
        self.make_offer(foreign_pickup)
        response = self.client.get(reverse("seller_pickup_detail", args=[foreign_pickup.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"Seller Offer", response.content)


class DriverPickupWorkflowTests(TestCase):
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
        self.seller = User.objects.create_user(email="driver-flow-seller@example.com", name="Seller", password="StrongPassword!123", phone="9876543201", role="SELLER")
        self.driver = User.objects.create_user(email="driver-flow-one@example.com", name="Driver One", password="StrongPassword!123", phone="9876543202", role="DRIVER")
        self.other_driver = User.objects.create_user(email="driver-flow-two@example.com", name="Driver Two", password="StrongPassword!123", phone="9876543203", role="DRIVER")
        self.material = Material.objects.create(material_name="Driver Flow Paper", status="ACTIVE")
        self.pickup = self.make_pickup()
        self.client.force_login(self.driver)

    def make_pickup(self, **kwargs):
        values = dict(
            seller=self.seller, material=self.material, estimated_weight="10.000",
            waste_photo=image_upload("driver-waste.jpg"), pickup_address="Private pickup address",
            preferred_date=date.today() + timedelta(days=1), instructions="Use side entrance.",
        )
        values.update(kwargs)
        return PickupRequest.objects.create(**values)

    def make_rate(self, *, material=None, quality_grade="A", status="ACTIVE", age_band="", purchase_rate="24.50"):
        return MaterialRate.objects.create(
            material=material or self.material,
            quality_grade=quality_grade,
            age_band=age_band,
            quality_criteria="Test criteria",
            purchase_rate=purchase_rate,
            selling_rate="30.00",
            status=status,
        )

    def test_driver_pickup_pages_load_shared_layout_css_after_dashboard_css(self):
        detail = self.client.get(
            reverse("driver-pickup-available-detail", args=[self.pickup.request_id])
        )
        html = detail.content.decode("utf-8")
        dashboard_css = "css/pages/dashboard.css"
        layout_css = "css/pages/authenticated-layout.css"
        self.assertEqual(html.count(dashboard_css), 1)
        self.assertLess(html.index(dashboard_css), html.index(layout_css))

        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        inspection = self.client.get(
            reverse("driver-pickup-inspect", args=[self.pickup.request_id])
        )
        inspection_html = inspection.content.decode("utf-8")
        self.assertEqual(inspection_html.count(dashboard_css), 1)
        self.assertLess(inspection_html.index(dashboard_css), inspection_html.index(layout_css))

    def submit_inspection(self, *, quality_grade="A", actual_weight="2.500", extra_data=None):
        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        payload = {
            "actual_weight": actual_weight,
            "quality_grade": quality_grade,
            "inspection_photo": image_upload("inspection-offer.jpg"),
        }
        payload.update(extra_data or {})
        return self.client.post(
            reverse("driver-pickup-inspect", args=[self.pickup.request_id]), payload
        )

    def make_accepted_offer(self, **collection_values):
        rate = self.make_rate()
        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        values = dict(
            request=self.pickup, driver=self.driver, rate=rate,
            actual_weight="2.500", quality_grade="A", purchase_rate=rate.purchase_rate,
            total_amount="61.25", seller_offer_status="ACCEPTED", collection_status="ACCEPTED",
        )
        values.update(collection_values)
        return Collection.objects.create(**values)

    def test_driver_detail_shows_accepted_offer_and_post_confirmation_form(self):
        self.make_accepted_offer()
        response = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        self.assertEqual(response.status_code, 200)
        for detail in (
            "Driver Flow Paper", "2.5 kg", "A", "24.50", "61.25",
            "Accepted offer details", "Accepted", "Offer Accepted",
        ):
            with self.subTest(detail=detail):
                self.assertContains(response, detail)
        self.assertContains(response, reverse("driver-pickup-confirm-collection", args=[self.pickup.pk]))
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertNotContains(response, 'name="actual_weight"')
        self.assertNotContains(response, 'name="quality_grade"')
        self.assertNotContains(response, 'name="purchase_rate"')

    def test_driver_detail_hides_confirmation_for_ineligible_offers(self):
        collection = self.make_accepted_offer()
        for offer_status, collection_status in (
            ("PENDING", "OFFER_PENDING"),
            ("DECLINED", "DECLINED"),
            ("PENDING", "REJECTED"),
            ("ACCEPTED", "COLLECTED"),
            ("ACCEPTED", "WAREHOUSE_PENDING"),
            ("ACCEPTED", "ACCEPTED"),
        ):
            with self.subTest(offer_status=offer_status, collection_status=collection_status):
                collection.seller_offer_status = offer_status
                collection.collection_status = collection_status
                if offer_status == "ACCEPTED" and collection_status == "ACCEPTED":
                    collection.total_amount = "60.00"  # Invalid snapshot: UI must follow backend eligibility.
                else:
                    collection.total_amount = "61.25"
                collection.save(update_fields=("seller_offer_status", "collection_status", "total_amount"))
                response = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "Confirm material collected")

    def test_confirmed_driver_detail_shows_pending_warehouse_and_payment_without_button(self):
        collection = self.make_accepted_offer()
        self.assertEqual(confirm_physical_collection(self.pickup.pk, self.driver.pk).outcome, COLLECTION_CONFIRMATION_CONFIRMED)
        response = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        self.assertContains(response, "Completed")
        self.assertContains(response, "Warehouse Verification Pending")
        self.assertContains(response, "Warehouse verification remains pending.")
        self.assertNotContains(response, "Confirm material collected")
        self.assertNotContains(response, reverse("driver-pickup-confirm-collection", args=[self.pickup.pk]))

    def test_payment_form_appears_only_after_collection_and_when_eligible(self):
        collection = self.make_accepted_offer()
        payment_url = reverse("driver-pickup-record-payment", args=[self.pickup.pk])
        before = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        self.assertNotContains(before, payment_url)
        self.assertEqual(confirm_physical_collection(self.pickup.pk, self.driver.pk).outcome, COLLECTION_CONFIRMATION_CONFIRMED)
        eligible = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        self.assertContains(eligible, payment_url)
        self.assertContains(eligible, "csrfmiddlewaretoken")
        self.assertContains(eligible, "Accepted offer amount:")
        self.assertContains(eligible, "Cash does not require a transaction reference.")
        self.assertContains(eligible, "UPI requires a transaction reference.")
        for forbidden in ("name=\"amount\"", "name=\"seller\"", "name=\"payment_status\"", "name=\"payment_date\"", "name=\"verified_by\"", "name=\"verified_at\""):
            self.assertNotContains(eligible, forbidden)

        states = (
            ("IN_PROGRESS", "WAREHOUSE_PENDING", "PENDING", "ACCEPTED", Decimal("61.25")),
            ("COMPLETED", "ACCEPTED", "PENDING", "ACCEPTED", Decimal("61.25")),
            ("COMPLETED", "WAREHOUSE_PENDING", "VERIFIED", "ACCEPTED", Decimal("61.25")),
            ("COMPLETED", "WAREHOUSE_PENDING", "PENDING", "PENDING", Decimal("61.25")),
            ("COMPLETED", "WAREHOUSE_PENDING", "PENDING", "ACCEPTED", Decimal("60.00")),
        )
        for pickup_status, collection_status, warehouse_status, offer_status, amount in states:
            with self.subTest(pickup_status=pickup_status, collection_status=collection_status, warehouse_status=warehouse_status, offer_status=offer_status):
                self.pickup.request_status = pickup_status
                self.pickup.save(update_fields=("request_status",))
                collection.collection_status = collection_status
                collection.warehouse_verification_status = warehouse_status
                collection.seller_offer_status = offer_status
                collection.total_amount = amount
                collection.save(update_fields=("collection_status", "warehouse_verification_status", "seller_offer_status", "total_amount"))
                response = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
                self.assertNotContains(response, payment_url)

    def test_pending_paid_and_failed_payment_details_hide_submission_form(self):
        collection = self.make_accepted_offer(collection_status="WAREHOUSE_PENDING")
        self.pickup.request_status = "COMPLETED"
        self.pickup.save(update_fields=("request_status",))
        cases = (
            ("PENDING_SELLER_CONFIRMATION", None, "Payment details are awaiting seller confirmation.", "Awaiting Your Confirmation"),
            ("PAID", timezone.now(), "Payment marked received; the confirmation source was not recorded.", "Received by seller"),
            ("FAILED", None, "This payment record requires admin follow-up.", "Failed"),
        )
        for status, paid_at, message, display in cases:
            with self.subTest(status=status):
                SellerPayment.objects.filter(collection=collection).delete()
                payment = SellerPayment.objects.create(
                    collection=collection, seller=self.seller, amount=collection.total_amount,
                    payment_method="UPI", transaction_reference="receipt-123",
                    payment_status=status, payment_date=paid_at,
                )
                response = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
                self.assertContains(response, "61.25")
                self.assertContains(response, "UPI")
                self.assertContains(response, payment.transaction_reference)
                self.assertContains(response, display)
                self.assertContains(response, message)
                self.assertNotContains(response, reverse("driver-pickup-record-payment", args=[self.pickup.pk]))
                if status == "PAID":
                    self.assertContains(response, "Payment date")
                else:
                    self.assertNotContains(response, "Payment date")

    def test_other_driver_cannot_access_assigned_pickup_detail(self):
        collection = self.make_accepted_offer(collection_status="WAREHOUSE_PENDING")
        self.pickup.request_status = "COMPLETED"
        self.pickup.save(update_fields=("request_status",))
        SellerPayment.objects.create(collection=collection, seller=self.seller, amount="61.25", payment_method="UPI", transaction_reference="private-payment-reference")
        self.client.force_login(self.other_driver)
        response = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"private-payment-reference", response.content)

    def test_existing_start_and_inspection_actions_remain_available(self):
        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "ASSIGNED"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        detail_url = reverse("driver-pickup-assigned-detail", args=[self.pickup.pk])
        assigned_response = self.client.get(detail_url)
        self.assertContains(assigned_response, reverse("driver-pickup-start", args=[self.pickup.pk]))
        self.client.post(reverse("driver-pickup-start", args=[self.pickup.pk]))
        progress_response = self.client.get(detail_url)
        self.assertContains(progress_response, reverse("driver-pickup-inspect", args=[self.pickup.pk]))

    def test_physical_collection_confirmation_preserves_offer_and_related_workflows(self):
        collection = self.make_accepted_offer()
        original_rate_id = collection.rate_id
        before_confirmation = timezone.now()
        response = self.client.post(reverse("driver-pickup-confirm-collection", args=[self.pickup.pk]), {
            "driver_id": self.other_driver.pk,
            "collection_status": "COMPLETED",
            "collection_date": "1900-01-01",
            "actual_weight": "999",
            "quality_grade": "REJECTED",
            "purchase_rate": "0.01",
            "total_amount": "0.01",
            "warehouse_verification_status": "VERIFIED",
            "payment_status": "PAID",
        })
        self.assertRedirects(response, reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        collection.refresh_from_db()
        self.pickup.refresh_from_db()
        after_confirmation = timezone.now()
        self.assertEqual(collection.collection_status, "WAREHOUSE_PENDING")
        self.assertEqual(self.pickup.request_status, "COMPLETED")
        self.assertGreaterEqual(collection.collection_date, before_confirmation)
        self.assertLessEqual(collection.collection_date, after_confirmation)
        self.assertEqual(collection.seller_offer_status, "ACCEPTED")
        self.assertEqual(collection.warehouse_verification_status, "PENDING")
        self.assertEqual(
            (collection.actual_weight, collection.quality_grade, collection.rate_id,
             collection.purchase_rate, collection.total_amount),
            (Decimal("2.500"), "A", original_rate_id, Decimal("24.50"), Decimal("61.25")),
        )
        self.assertEqual(SellerPayment.objects.count(), 0)
        self.assertEqual(Inventory.objects.count(), 0)

    def test_confirmation_requires_post_and_authorized_active_driver(self):
        self.make_accepted_offer()
        url = reverse("driver-pickup-confirm-collection", args=[self.pickup.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(url).status_code, 302)
        self.client.force_login(self.driver)
        for role in ("SELLER", "BUYER_ADMIN", "BUYER_MANAGER", "ADMIN"):
            user = User.objects.create_user(
                email=f"confirm-{role.lower()}@example.com", name=role,
                password="StrongPassword!123", phone="9876543290", role=role,
                is_staff=(role == "ADMIN"),
            )
            self.client.force_login(user)
            self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.other_driver)
        self.assertEqual(self.client.post(url).status_code, 302)
        self.client.force_login(self.driver)
        self.driver.status = "INACTIVE"
        self.driver.save(update_fields=("status",))
        self.assertEqual(self.client.post(url).status_code, 302)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_confirmation_rejects_missing_collection_and_ineligible_states(self):
        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        self.assertEqual(confirm_physical_collection(self.pickup.pk, self.driver.pk).outcome, COLLECTION_CONFIRMATION_STALE)
        self.assertEqual(confirm_physical_collection(self.pickup.pk + 999, self.driver.pk).outcome, COLLECTION_CONFIRMATION_NOT_FOUND)

        for offer_status, collection_status, request_status in (
            ("PENDING", "OFFER_PENDING", "IN_PROGRESS"),
            ("DECLINED", "DECLINED", "REJECTED"),
            ("ACCEPTED", "REJECTED", "IN_PROGRESS"),
            ("ACCEPTED", "ACCEPTED", "ASSIGNED"),
        ):
            self.pickup.request_status = request_status
            self.pickup.save(update_fields=("request_status",))
            collection = self.make_accepted_offer(
                seller_offer_status=offer_status, collection_status=collection_status,
            ) if not Collection.objects.filter(request=self.pickup).exists() else Collection.objects.get(request=self.pickup)
            collection.seller_offer_status = offer_status
            collection.collection_status = collection_status
            collection.save(update_fields=("seller_offer_status", "collection_status"))
            before = (self.pickup.request_status, collection.collection_status, collection.collection_date)
            self.assertEqual(confirm_physical_collection(self.pickup.pk, self.driver.pk).outcome, COLLECTION_CONFIRMATION_STALE)
            self.pickup.refresh_from_db()
            collection.refresh_from_db()
            self.assertEqual((self.pickup.request_status, collection.collection_status, collection.collection_date), before)

    def test_repeated_confirmation_is_stale_and_does_not_change_date(self):
        collection = self.make_accepted_offer()
        first = confirm_physical_collection(self.pickup.pk, self.driver.pk)
        collection.refresh_from_db()
        first_date = collection.collection_date
        second = confirm_physical_collection(self.pickup.pk, self.driver.pk)
        collection.refresh_from_db()
        self.assertEqual(first.outcome, COLLECTION_CONFIRMATION_CONFIRMED)
        self.assertEqual(second.outcome, COLLECTION_CONFIRMATION_STALE)
        self.assertEqual(collection.collection_date, first_date)

    def test_confirmation_rejects_invalid_offer_snapshots(self):
        collection = self.make_accepted_offer(total_amount="60.00")
        self.assertEqual(confirm_physical_collection(self.pickup.pk, self.driver.pk).outcome, COLLECTION_CONFIRMATION_STALE)
        self.pickup.refresh_from_db()
        collection.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")
        self.assertEqual(collection.collection_status, "ACCEPTED")

    def test_confirmation_does_not_require_historical_rate_to_remain_active(self):
        collection = self.make_accepted_offer()
        collection.rate.status = "INACTIVE"
        collection.rate.save(update_fields=("status",))
        result = confirm_physical_collection(self.pickup.pk, self.driver.pk)
        self.assertEqual(result.outcome, COLLECTION_CONFIRMATION_CONFIRMED)

    def test_driver_access_and_role_denials(self):
        driver_pages = (
            "driver-dashboard", "driver-pickup-available-list", "driver-pickup-assigned-list",
        )
        for name in driver_pages:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        for role in ("SELLER", "BUYER_ADMIN", "BUYER_MANAGER", "ADMIN"):
            user = User.objects.create_user(email=f"{role.lower()}-deny@example.com", name=role, password="StrongPassword!123", phone="9876543299", role=role, is_staff=(role == "ADMIN"))
            self.client.force_login(user)
            for name in driver_pages:
                with self.subTest(role=role, page=name):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_anonymous_driver_page_redirects_to_login(self):
        self.client.logout()
        response = self.client.get(reverse("driver-dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_inactive_driver_cannot_access_or_perform_actions(self):
        self.driver.status = "INACTIVE"
        self.driver.save(update_fields=("status",))
        # Django's auth middleware treats inactive users as anonymous before view authorization.
        self.assertEqual(self.client.get(reverse("driver-dashboard")).status_code, 302)
        self.assertEqual(self.client.post(reverse("driver-pickup-accept", args=[self.pickup.request_id])).status_code, 302)
        self.pickup.refresh_from_db()
        self.assertIsNone(self.pickup.assigned_driver)

    def test_available_pages_show_only_pending_unassigned_requests_and_detail(self):
        assigned = self.make_pickup(assigned_driver=self.other_driver, request_status="ASSIGNED", pickup_address="Assigned address")
        not_pending = self.make_pickup(request_status="CANCELLED", pickup_address="Cancelled address")
        response = self.client.get(reverse("driver-pickup-available-list"))
        self.assertContains(response, f"Request #{self.pickup.request_id}")
        self.assertNotContains(response, "Assigned address")
        self.assertNotContains(response, "Cancelled address")
        detail = self.client.get(reverse("driver-pickup-available-detail", args=[self.pickup.request_id]))
        # A pending pickup has no inspected offer amount yet.
        self.assertNotContains(detail, "Total offer amount")
        self.assertNotContains(detail, "₹")
        self.assertContains(detail, "Use side entrance.")
        self.assertEqual(self.client.get(reverse("driver-pickup-available-detail", args=[assigned.request_id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("driver-pickup-available-detail", args=[not_pending.request_id])).status_code, 404)

    def test_accept_is_post_only_assigns_current_driver_and_cannot_be_overwritten(self):
        url = reverse("driver-pickup-accept", args=[self.pickup.request_id])
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.client.post(url, {"driver_id": self.other_driver.pk, "assigned_driver": self.other_driver.pk})
        self.assertEqual(response.status_code, 302)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.assigned_driver, self.driver)
        self.assertEqual(self.pickup.request_status, "ASSIGNED")
        self.client.force_login(self.other_driver)
        self.client.post(url)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.assigned_driver, self.driver)
        self.assertEqual(self.pickup.request_status, "ASSIGNED")

    def test_invalid_status_cannot_be_accepted(self):
        self.pickup.request_status = "CANCELLED"
        self.pickup.save(update_fields=("request_status",))
        self.client.post(reverse("driver-pickup-accept", args=[self.pickup.request_id]))
        self.pickup.refresh_from_db()
        self.assertIsNone(self.pickup.assigned_driver)
        self.assertEqual(self.pickup.request_status, "CANCELLED")

    def test_assigned_work_is_private_and_start_requires_owner_and_assigned_status(self):
        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "ASSIGNED"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        self.assertEqual(self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.request_id])).status_code, 200)
        self.client.force_login(self.other_driver)
        self.assertEqual(self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.request_id])).status_code, 404)
        self.assertEqual(self.client.post(reverse("driver-pickup-start", args=[self.pickup.request_id])).status_code, 404)
        self.client.force_login(self.driver)
        response = self.client.post(reverse("driver-pickup-start", args=[self.pickup.request_id]))
        self.assertEqual(response.status_code, 302)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")
        self.client.post(reverse("driver-pickup-start", args=[self.pickup.request_id]))
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_inspection_validation_and_server_controlled_fields(self):
        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        url = reverse("driver-pickup-inspect", args=[self.pickup.request_id])
        base = {"actual_weight": "2.500", "quality_grade": "A", "rate": "123", "purchase_rate": "999", "total_amount": "999"}
        for value in ("0", "-1"):
            response = self.client.post(url, {**base, "actual_weight": value, "inspection_photo": image_upload("invalid-weight.jpg")})
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Actual weight must be greater than zero.")
        response = self.client.post(url, {**base, "quality_grade": "Z", "inspection_photo": image_upload("invalid-grade.jpg")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Collection.objects.count(), 0)
        response = self.client.post(url, base)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Upload an inspection photo.")
        response = self.client.post(url, {**base, "inspection_photo": SimpleUploadedFile("fake.jpg", b"not an image", content_type="image/jpeg")})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "valid image")
        response = self.client.post(url, {**base, "inspection_photo": SimpleUploadedFile("large.jpg", b"x" * (MAX_WASTE_PHOTO_SIZE + 1), content_type="image/jpeg")})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "5 MB or smaller")
        response = self.client.post(url, {**base, "inspection_photo": image_upload("inspection.jpg")})
        self.assertEqual(response.status_code, 302)
        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.driver, self.driver)
        self.assertEqual(collection.actual_weight, 2.5)
        self.assertEqual(collection.quality_grade, "A")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")
        duplicate = self.client.post(url, {**base, "inspection_photo": image_upload("duplicate.jpg")})
        self.assertEqual(duplicate.status_code, 302)
        self.assertEqual(Collection.objects.filter(request=self.pickup).count(), 1)

    def test_driver_cannot_inspect_another_drivers_pickup(self):
        self.pickup.assigned_driver = self.other_driver
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        self.assertEqual(self.client.get(reverse("driver-pickup-inspect", args=[self.pickup.request_id])).status_code, 404)

    def test_seller_detail_shows_inspection_without_claiming_an_offer(self):
        self.pickup.assigned_driver = self.driver
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("assigned_driver", "request_status"))
        Collection.objects.create(request=self.pickup, driver=self.driver, actual_weight="2.500", quality_grade="A", collection_status="INSPECTED")
        self.client.force_login(self.seller)
        response = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.request_id]))
        self.assertContains(response, "No active purchase rate is configured for this material and grade")
        self.assertNotContains(response, "Offered amount")

    def test_one_active_matching_rate_generates_offer_and_keeps_pickup_in_progress(self):
        rate = self.make_rate(purchase_rate="24.50")

        with self.captureOnCommitCallbacks(execute=True):
            response = self.submit_inspection()

        self.assertEqual(response.status_code, 302)
        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.rate, rate)
        self.assertEqual(collection.purchase_rate, Decimal("24.50"))
        self.assertEqual(collection.total_amount, Decimal("61.25"))
        self.assertEqual(collection.seller_offer_status, "PENDING")
        self.assertEqual(collection.collection_status, "OFFER_PENDING")
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")
        notifications = self.seller.notifications.filter(
            message__startswith="Your waste inspection is complete."
        )
        self.assertEqual(notifications.count(), 1)
        notification = notifications.get()
        self.assertEqual(notification.title, "New offer: Driver Flow Paper")
        self.assertIn("₹24.50/kg", notification.message)
        self.assertIn("2.5 kg", notification.message)
        self.assertIn("total ₹61.25", notification.message)
        self.assertEqual(notification.notification_type, "PICKUP")
        self.assertEqual(notification.target_url, reverse("seller_pickup_detail", args=[self.pickup.pk]))
        other_seller = User.objects.create_user(
            email="inspection-notification-other@example.com",
            name="Other Seller",
            password="StrongPassword!123",
            phone="9876500399",
            role="SELLER",
        )
        self.assertFalse(other_seller.notifications.filter(
            message__startswith="Your waste inspection is complete."
        ).exists())
        with self.captureOnCommitCallbacks(execute=True):
            duplicate = self.client.post(
                reverse("driver-pickup-inspect", args=[self.pickup.request_id]),
                {
                    "actual_weight": "2.500",
                    "quality_grade": "A",
                    "inspection_photo": image_upload("duplicate-notification.jpg"),
                },
            )
        self.assertEqual(duplicate.status_code, 302)
        self.assertEqual(notifications.count(), 1)
        self.client.force_login(self.seller)
        opened = self.client.post(reverse("notification-open", args=[notification.pk]))
        self.assertRedirects(opened, notification.target_url)
        offer_page = self.client.get(notification.target_url)
        self.assertContains(offer_page, "Accept offer")
        self.assertContains(offer_page, "Reject offer")

    def test_inactive_rate_is_ignored_and_inspection_is_preserved(self):
        self.make_rate(status="INACTIVE")

        self.submit_inspection()

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)
        self.assertTrue(collection.inspection_photo.name)
        self.assertFalse(self.seller.notifications.exists())

    def test_wrong_material_rate_is_ignored(self):
        other_material = Material.objects.create(material_name="Other Offer Material")
        self.make_rate(material=other_material)

        self.submit_inspection()

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.total_amount)

    def test_wrong_grade_rate_is_ignored(self):
        self.make_rate(quality_grade="B")

        self.submit_inspection(quality_grade="A")

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.total_amount)

    def test_age_band_is_ignored_when_matching_rate(self):
        rate = self.make_rate(age_band="MVP ignores this value")

        self.submit_inspection()

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.rate, rate)
        self.assertEqual(collection.collection_status, "OFFER_PENDING")

    def test_no_matching_rate_preserves_inspection_without_offer(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.submit_inspection()

        self.assertEqual(response.status_code, 302)
        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.actual_weight, Decimal("2.500"))
        self.assertEqual(collection.quality_grade, "A")
        self.assertTrue(collection.inspection_photo.name)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")
        self.assertFalse(self.seller.notifications.filter(
            message__startswith="Your waste inspection is complete."
        ).exists())

    def test_multiple_matching_active_rates_do_not_generate_offer(self):
        rate = self.make_rate()
        second_matching_rate = MaterialRate(
            material=self.material,
            quality_grade="A",
            age_band="Another value, still ignored",
            quality_criteria="Duplicate legacy rate",
            purchase_rate="25.00",
            selling_rate="30.00",
            status="ACTIVE",
        )

        with patch("waste_collection.services.MaterialRate.objects.select_for_update") as lock_rates:
            lock_rates.return_value.filter.return_value = [rate, second_matching_rate]
            self.submit_inspection()

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)

    def test_rejected_grade_preserves_inspection_without_offer(self):
        self.make_rate(quality_grade="REJECTED")

        self.submit_inspection(quality_grade="REJECTED")

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.quality_grade, "REJECTED")
        self.assertTrue(collection.inspection_photo.name)
        self.assertEqual(collection.collection_status, "REJECTED")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_amount_uses_decimal_round_half_up(self):
        self.make_rate(purchase_rate="1.00")

        self.submit_inspection(actual_weight="1.005")

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.total_amount, Decimal("1.01"))

    def test_forged_pricing_and_offer_fields_do_not_override_generated_offer(self):
        rate = self.make_rate(purchase_rate="12.00")

        self.submit_inspection(
            extra_data={
                "rate": "99999",
                "purchase_rate": "99999",
                "total_amount": "99999",
                "seller_offer_status": "ACCEPTED",
            }
        )

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.rate, rate)
        self.assertEqual(collection.purchase_rate, Decimal("12.00"))
        self.assertEqual(collection.total_amount, Decimal("30.00"))
        self.assertEqual(collection.seller_offer_status, "PENDING")
        self.assertEqual(collection.collection_status, "OFFER_PENDING")

    def test_amount_overflow_preserves_inspection_without_offer(self):
        self.make_rate(purchase_rate="99999999.99")

        response = self.submit_inspection(actual_weight="9999999.999")

        self.assertEqual(response.status_code, 302)
        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.actual_weight, Decimal("9999999.999"))
        self.assertEqual(collection.quality_grade, "A")
        self.assertTrue(collection.inspection_photo.name)
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)
        self.assertEqual(collection.seller_offer_status, "PENDING")
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertEqual(
            generate_seller_offer(collection.pk).outcome,
            OFFER_AMOUNT_OVERFLOW,
        )
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_maximum_valid_total_amount_is_accepted(self):
        self.make_rate(purchase_rate="1001.00")

        self.submit_inspection(actual_weight="9990009.990")

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.total_amount, Decimal("9999999999.99"))
        self.assertEqual(collection.collection_status, "OFFER_PENDING")

    def test_stale_pickup_statuses_are_ineligible_and_leave_offer_fields_unchanged(self):
        for status in ("CANCELLED", "COMPLETED", "REJECTED"):
            with self.subTest(status=status):
                pickup = self.make_pickup(
                    assigned_driver=self.driver,
                    request_status=status,
                    pickup_address=f"{status} address",
                )
                collection = Collection.objects.create(
                    request=pickup,
                    driver=self.driver,
                    actual_weight="2.500",
                    quality_grade="A",
                    collection_status="INSPECTED",
                )
                before = (
                    collection.rate_id,
                    collection.purchase_rate,
                    collection.total_amount,
                    collection.seller_offer_status,
                    collection.collection_status,
                )

                result = generate_seller_offer(collection.pk)

                self.assertEqual(result.outcome, OFFER_INELIGIBLE)
                collection.refresh_from_db()
                self.assertEqual(
                    (
                        collection.rate_id,
                        collection.purchase_rate,
                        collection.total_amount,
                        collection.seller_offer_status,
                        collection.collection_status,
                    ),
                    before,
                )

    def test_repeated_service_call_does_not_change_offer_or_seller_decision(self):
        self.make_rate(purchase_rate="12.00")
        self.submit_inspection()
        collection = Collection.objects.get(request=self.pickup)
        original_offer = (
            collection.rate_id,
            collection.purchase_rate,
            collection.total_amount,
            collection.seller_offer_status,
            collection.collection_status,
        )

        result = generate_seller_offer(collection.pk)

        self.assertEqual(result.outcome, OFFER_INELIGIBLE)
        collection.refresh_from_db()
        self.assertEqual(
            (
                collection.rate_id,
                collection.purchase_rate,
                collection.total_amount,
                collection.seller_offer_status,
                collection.collection_status,
            ),
            original_offer,
        )

        collection.seller_offer_status = "ACCEPTED"
        collection.collection_status = "ACCEPTED"
        collection.save(update_fields=("seller_offer_status", "collection_status"))
        decided_offer = (
            collection.rate_id,
            collection.purchase_rate,
            collection.total_amount,
            collection.seller_offer_status,
            collection.collection_status,
        )
        self.assertEqual(generate_seller_offer(collection.pk).outcome, OFFER_INELIGIBLE)
        collection.refresh_from_db()
        self.assertEqual(
            (
                collection.rate_id,
                collection.purchase_rate,
                collection.total_amount,
                collection.seller_offer_status,
                collection.collection_status,
            ),
            decided_offer,
        )

    def test_service_database_error_keeps_saved_inspection_and_logs_failure(self):
        def fail_inside_service_savepoint(collection_id):
            with transaction.atomic():
                Collection.objects.filter(pk=collection_id).update(
                    collection_status="OFFER_PENDING"
                )
                raise DatabaseError("simulated offer persistence failure")

        with self.assertLogs("waste_collection.views", level="ERROR"):
            with patch(
                "waste_collection.views.generate_seller_offer",
                side_effect=fail_inside_service_savepoint,
            ):
                response = self.submit_inspection()

        self.assertEqual(response.status_code, 302)
        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertEqual(collection.actual_weight, Decimal("2.500"))
        self.assertTrue(collection.inspection_photo.name)
        self.assertIsNone(collection.rate_id)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)


class CollectionAdminTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            email="collection-admin@example.com",
            name="Collection Admin",
            password="StrongPassword!123",
            phone="9876500020",
        )
        self.seller = User.objects.create_user(
            email="collection-admin-seller@example.com",
            name="Admin Test Seller",
            password="StrongPassword!123",
            phone="9876500021",
            role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="collection-admin-driver@example.com",
            name="Admin Test Driver",
            password="StrongPassword!123",
            phone="9876500022",
            role="DRIVER",
        )
        self.material = Material.objects.create(material_name="Collection Admin Material")
        self.client.force_login(self.admin_user)
        self.client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = self.client.cookies[
            settings.SESSION_COOKIE_NAME
        ].value
        self.changelist_url = reverse("admin:waste_collection_collection_changelist")
        self.collection_admin = admin.site._registry[Collection]

    def make_rate(self, *, grade="A", purchase_rate="10.00"):
        return MaterialRate.objects.create(
            material=self.material,
            quality_grade=grade,
            age_band="Ignored admin test band",
            quality_criteria="Admin action test criteria",
            purchase_rate=purchase_rate,
            selling_rate="15.00",
            status="ACTIVE",
        )

    def make_collection(
        self,
        *,
        grade="A",
        request_status="IN_PROGRESS",
        collection_status="INSPECTED",
        actual_weight="2.500",
        rate=None,
        purchase_rate=None,
        total_amount=None,
        address="Collection admin test address",
    ):
        pickup = PickupRequest.objects.create(
            seller=self.seller,
            material=self.material,
            estimated_weight="3.000",
            waste_photo="pickup_photos/admin-test.jpg",
            pickup_address=address,
            preferred_date=date.today(),
            assigned_driver=self.driver,
            request_status=request_status,
        )
        return Collection.objects.create(
            request=pickup,
            driver=self.driver,
            actual_weight=actual_weight,
            quality_grade=grade,
            collection_status=collection_status,
            rate=rate,
            purchase_rate=purchase_rate,
            total_amount=total_amount,
        )

    def run_offer_action(self, *collections):
        return self.client.post(
            self.changelist_url,
            {
                "action": "generate_seller_offers",
                "_selected_action": [str(collection.pk) for collection in collections],
            },
            follow=True,
        )

    def test_collection_admin_lists_useful_data_and_unresolved_filter_excludes_rejected(self):
        unresolved = self.make_collection(address="Unresolved admin inspection")
        rejected = self.make_collection(
            grade="REJECTED",
            collection_status="REJECTED",
            address="Rejected admin inspection",
        )

        response = self.client.get(
            self.changelist_url,
            {"inspection_resolution": "unresolved"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "collection-admin-seller@example.com")
        self.assertContains(response, "Collection Admin Material")
        self.assertContains(response, f"{unresolved.collection_id}")
        self.assertNotContains(response, "Rejected admin inspection")
        self.assertIn(InspectionResolutionFilter, self.collection_admin.list_filter)
        readonly_fields = self.collection_admin.readonly_fields
        for field in (
            "actual_weight",
            "quality_grade",
            "inspection_photo",
            "rate",
            "purchase_rate",
            "total_amount",
            "seller_offer_status",
            "collection_status",
            "warehouse_verification_status",
        ):
            with self.subTest(field=field):
                self.assertIn(field, readonly_fields)
        admin_request = RequestFactory().get(self.changelist_url)
        admin_request.user = self.admin_user
        self.assertFalse(self.collection_admin.has_add_permission(admin_request))

    def test_admin_action_generates_offer_for_selected_eligible_inspection(self):
        rate = self.make_rate(purchase_rate="12.00")
        collection = self.make_collection()

        response = self.run_offer_action(collection)

        collection.refresh_from_db()
        self.assertEqual(collection.rate, rate)
        self.assertEqual(collection.purchase_rate, Decimal("12.00"))
        self.assertEqual(collection.total_amount, Decimal("30.00"))
        self.assertEqual(collection.collection_status, "OFFER_PENDING")
        self.assertContains(response, "Generated: 1")

    def test_admin_action_counts_missing_ambiguous_rejected_overflow_and_stale_rows(self):
        self.make_rate(grade="A")
        self.make_rate(grade="C", purchase_rate="99999999.99")
        missing = self.make_collection(grade="B", address="Missing rate")
        ambiguous = self.make_collection(grade="B", address="Ambiguous rate")
        rejected = self.make_collection(
            grade="REJECTED",
            address="Rejected grade",
        )
        overflow = self.make_collection(
            grade="C",
            actual_weight="9999999.999",
            address="Overflow amount",
        )
        stale = self.make_collection(
            grade="A",
            request_status="CANCELLED",
            address="Stale pickup",
        )
        real_service = generate_seller_offer

        def return_ambiguous_for_selected(collection_id):
            if collection_id == ambiguous.pk:
                return OfferGenerationResult(
                    OFFER_AMBIGUOUS_RATE,
                    collection_id=collection_id,
                    matching_rate_count=2,
                )
            return real_service(collection_id)

        with patch(
            "waste_collection.admin.generate_seller_offer",
            side_effect=return_ambiguous_for_selected,
        ):
            response = self.run_offer_action(
                missing,
                ambiguous,
                rejected,
                overflow,
                stale,
            )

        for expected in (
            "missing rate: 1",
            "ambiguous rate: 1",
            "rejected: 1",
            "amount overflow: 1",
            "ineligible: 1",
            "failures: 0",
        ):
            with self.subTest(result=expected):
                self.assertContains(response, expected)
        for row in (missing, ambiguous, overflow, stale):
            row.refresh_from_db()
            self.assertIsNone(row.rate_id)
            self.assertIsNone(row.purchase_rate)
            self.assertIsNone(row.total_amount)
        rejected.refresh_from_db()
        self.assertEqual(rejected.collection_status, "REJECTED")

    def test_admin_action_processes_rows_independently_and_counts_failures(self):
        self.make_rate()
        successful = self.make_collection(address="Successful action row")
        failing = self.make_collection(address="Failing action row")
        real_service = generate_seller_offer

        def fail_one_row(collection_id):
            if collection_id == failing.pk:
                raise RuntimeError("simulated per-row failure")
            return real_service(collection_id)

        with self.assertLogs("waste_collection.admin", level="ERROR"):
            with patch(
                "waste_collection.admin.generate_seller_offer",
                side_effect=fail_one_row,
            ):
                response = self.run_offer_action(successful, failing)

        successful.refresh_from_db()
        failing.refresh_from_db()
        self.assertEqual(successful.collection_status, "OFFER_PENDING")
        self.assertEqual(failing.collection_status, "INSPECTED")
        self.assertContains(response, "Generated: 1")
        self.assertContains(response, "failures: 1")

    def test_admin_action_rerun_is_safe_for_existing_offer(self):
        self.make_rate(purchase_rate="12.00")
        collection = self.make_collection()
        first_response = self.run_offer_action(collection)
        collection.refresh_from_db()
        original_offer = (
            collection.rate_id,
            collection.purchase_rate,
            collection.total_amount,
            collection.seller_offer_status,
            collection.collection_status,
        )

        second_response = self.run_offer_action(collection)

        collection.refresh_from_db()
        self.assertContains(first_response, "Generated: 1")
        self.assertContains(second_response, "ineligible: 1")
        self.assertEqual(
            (
                collection.rate_id,
                collection.purchase_rate,
                collection.total_amount,
                collection.seller_offer_status,
                collection.collection_status,
            ),
            original_offer,
        )


class DriverAcceptanceConcurrencyTests(TransactionTestCase):
    """Exercise two simultaneous PostgreSQL requests on independent connections."""
    reset_sequences = True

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

    def test_only_one_concurrent_driver_acceptance_succeeds(self):
        if connection.vendor != "postgresql":
            self.skipTest("select_for_update concurrency requires PostgreSQL")
        seller = User.objects.create_user(email="concurrent-seller@example.com", name="Seller", password="StrongPassword!123", phone="9876543210", role="SELLER")
        drivers = [
            User.objects.create_user(email=f"concurrent-driver-{i}@example.com", name=f"Driver {i}", password="StrongPassword!123", phone=f"98765432{i:02d}", role="DRIVER")
            for i in (1, 2)
        ]
        material = Material.objects.create(material_name="Concurrent Paper", status="ACTIVE")
        pickup = PickupRequest.objects.create(
            seller=seller, material=material, estimated_weight="1.000", waste_photo=image_upload("concurrent.jpg"),
            pickup_address="Address", preferred_date=date.today(),
        )
        barrier = Barrier(2)
        url = reverse("driver-pickup-accept", args=[pickup.request_id])

        def accept_as(user_id):
            close_old_connections()
            try:
                user = User.objects.get(pk=user_id)
                barrier.wait(timeout=5)
                from django.test import Client
                client = Client()
                client.force_login(user)
                response = client.post(url)
                return response.status_code, response["Location"]
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(accept_as, [user.pk for user in drivers]))
        pickup.refresh_from_db()
        self.assertEqual([status for status, _ in results], [302, 302])
        destinations = [location for _, location in results]
        self.assertEqual(destinations.count(reverse("driver-pickup-assigned-detail", args=[pickup.pk])), 1)
        self.assertEqual(destinations.count(reverse("driver-pickup-available-list")), 1)
        self.assertIn(pickup.assigned_driver_id, [user.pk for user in drivers])
        self.assertEqual(pickup.request_status, "ASSIGNED")


class SellerOfferDecisionConcurrencyTests(TransactionTestCase):
    """Exercise competing seller decisions on independent PostgreSQL connections."""
    reset_sequences = True

    def test_only_one_concurrent_accept_or_decline_decision_wins(self):
        from django.test import Client

        if connection.vendor != "postgresql":
            self.skipTest("select_for_update concurrency requires PostgreSQL")

        seller = User.objects.create_user(
            email="concurrent-offer-seller@example.com", name="Seller",
            password="StrongPassword!123", phone="9876500001", role="SELLER",
        )
        driver = User.objects.create_user(
            email="concurrent-offer-driver@example.com", name="Driver",
            password="StrongPassword!123", phone="9876500002", role="DRIVER",
        )
        material = Material.objects.create(material_name="Concurrent Offer Material")
        rate = MaterialRate.objects.create(
            material=material, quality_grade="A", age_band="",
            quality_criteria="Concurrency test rate", purchase_rate="24.50",
            selling_rate="30.00", status="ACTIVE",
        )
        pickup = PickupRequest.objects.create(
            seller=seller, material=material, estimated_weight="3.000",
            waste_photo="pickup_photos/concurrent-offer.jpg",
            pickup_address="Concurrency test address", preferred_date=date.today(),
            request_status="IN_PROGRESS",
        )
        collection = Collection.objects.create(
            request=pickup, driver=driver, rate=rate, actual_weight="2.500",
            quality_grade="A", purchase_rate="24.50", total_amount="61.25",
            seller_offer_status="PENDING", collection_status="OFFER_PENDING",
        )

        barrier = Barrier(2)
        decision_urls = {
            "accept": reverse("seller_offer_accept", args=[pickup.request_id]),
            "decline": reverse("seller_offer_decline", args=[pickup.request_id]),
        }

        def submit_decision(decision):
            close_old_connections()
            try:
                user = User.objects.get(pk=seller.pk)
                client = Client()
                client.force_login(user)
                barrier.wait(timeout=10)
                response = client.post(decision_urls[decision], follow=True)
                return response.status_code, response.content.decode()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(submit_decision, ("accept", "decline")))

        self.assertEqual([status for status, _content in results], [200, 200])
        responses = [content for _status, content in results]
        accepted_messages = sum(
            f"Offer for pickup request #{pickup.request_id} accepted." in content
            for content in responses
        )
        declined_messages = sum(
            f"Offer for pickup request #{pickup.request_id} declined." in content
            for content in responses
        )
        stale_messages = sum(
            "This offer has already been decided or is no longer available." in content
            for content in responses
        )
        self.assertEqual(accepted_messages + declined_messages, 1)
        self.assertEqual(stale_messages, 1)

        collection.refresh_from_db()
        pickup.refresh_from_db()
        if accepted_messages:
            expected = ("ACCEPTED", "ACCEPTED", "IN_PROGRESS")
        else:
            expected = ("DECLINED", "DECLINED", "REJECTED")
        self.assertEqual(
            (
                collection.seller_offer_status,
                collection.collection_status,
                pickup.request_status,
            ),
            expected,
        )

    def test_seller_decline_racing_with_physical_confirmation_is_serialized(self):
        if connection.vendor != "postgresql":
            self.skipTest("select_for_update concurrency requires PostgreSQL")

        seller = User.objects.create_user(
            email="confirm-race-seller@example.com", name="Seller",
            password="StrongPassword!123", phone="9876500011", role="SELLER",
        )
        driver = User.objects.create_user(
            email="confirm-race-driver@example.com", name="Driver",
            password="StrongPassword!123", phone="9876500012", role="DRIVER",
        )
        material = Material.objects.create(material_name="Confirmation Race Material")
        rate = MaterialRate.objects.create(
            material=material, quality_grade="A", age_band="",
            quality_criteria="Race test rate", purchase_rate="24.50",
            selling_rate="30.00", status="ACTIVE",
        )
        pickup = PickupRequest.objects.create(
            seller=seller, material=material, estimated_weight="3.000",
            waste_photo="pickup_photos/confirmation-race.jpg",
            pickup_address="Race test address", preferred_date=date.today(),
            assigned_driver=driver, request_status="IN_PROGRESS",
        )
        collection = Collection.objects.create(
            request=pickup, driver=driver, rate=rate, actual_weight="2.500",
            quality_grade="A", purchase_rate="24.50", total_amount="61.25",
            seller_offer_status="ACCEPTED", collection_status="ACCEPTED",
        )
        barrier = Barrier(2)

        def apply(action):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                if action == "decline":
                    return decide_seller_offer(pickup.pk, seller.pk, "DECLINED").outcome
                return confirm_physical_collection(pickup.pk, driver.pk).outcome
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            decline_outcome, confirmation_outcome = executor.map(apply, ("decline", "confirm"))

        pickup.refresh_from_db()
        collection.refresh_from_db()
        if confirmation_outcome == COLLECTION_CONFIRMATION_CONFIRMED:
            self.assertEqual(decline_outcome, OFFER_DECISION_STALE)
            self.assertEqual((pickup.request_status, collection.seller_offer_status, collection.collection_status),
                             ("COMPLETED", "ACCEPTED", "WAREHOUSE_PENDING"))
        else:
            self.assertEqual(confirmation_outcome, COLLECTION_CONFIRMATION_STALE)
            self.assertEqual(decline_outcome, OFFER_DECISION_DECLINED)
            self.assertEqual((pickup.request_status, collection.seller_offer_status, collection.collection_status),
                             ("REJECTED", "DECLINED", "DECLINED"))


class SellerPaymentWorkflowTests(TestCase):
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
        self.seller = User.objects.create_user(email="pay-seller@example.com", name="Seller", password="StrongPassword!123", phone="9876500101", role="SELLER")
        self.driver = User.objects.create_user(email="pay-driver@example.com", name="Driver", password="StrongPassword!123", phone="9876500102", role="DRIVER")
        self.material = Material.objects.create(material_name="Payment Test Material")
        self.rate = MaterialRate.objects.create(material=self.material, quality_grade="A", age_band="", quality_criteria="Test", purchase_rate="24.50", selling_rate="30.00", status="ACTIVE")
        self.pickup = PickupRequest.objects.create(seller=self.seller, material=self.material, estimated_weight="3.000", waste_photo="pickup_photos/payment-test.jpg", pickup_address="Test address", preferred_date=date.today(), assigned_driver=self.driver, request_status="COMPLETED")
        self.collection_date = timezone.now()
        self.receipt_number = "PAYMENT-TEST-RECEIPT-001"
        self.collection = Collection.objects.create(request=self.pickup, driver=self.driver, rate=self.rate, actual_weight="2.500", quality_grade="A", purchase_rate="24.50", total_amount="61.25", seller_offer_status="ACCEPTED", collection_status="WAREHOUSE_PENDING", warehouse_verification_status="PENDING", collection_date=self.collection_date, receipt_number=self.receipt_number, inspection_photo=image_upload("payment-inspection-evidence.jpg"))
        self.inspection_photo_name = self.collection.inspection_photo.name

    def workflow_snapshot(self):
        self.pickup.refresh_from_db()
        self.collection.refresh_from_db()
        self.assertEqual(self.collection.collection_date, self.collection_date)
        self.assertEqual(self.collection.receipt_number, self.receipt_number)
        self.assertTrue(self.collection.inspection_photo.name)
        self.assertEqual(self.collection.inspection_photo.name, self.inspection_photo_name)
        return (
            self.pickup.request_status,
            self.collection.collection_status,
            self.collection.warehouse_verification_status,
            self.collection.seller_offer_status,
            self.collection.rate_id,
            self.collection.actual_weight,
            self.collection.quality_grade,
            self.collection.purchase_rate,
            self.collection.total_amount,
            self.collection.collection_date,
            self.collection.receipt_number,
            self.collection.inspection_photo.name,
        )

    def make_admin_user(self, *, role="ADMIN", status="ACTIVE"):
        user = User.objects.create_user(
            email=f"pay-action-{role.lower()}-{status.lower()}@example.com",
            name="Payment Admin",
            password="StrongPassword!123",
            phone="9876500199",
            role=role,
            status=status,
            is_staff=True,
        )
        user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="waste_collection",
                codename="change_sellerpayment",
            )
        )
        return user

    def run_payment_admin_action(self, user, action, payment):
        self.client.force_login(user)
        self.client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = self.client.cookies[
            settings.SESSION_COOKIE_NAME
        ].value
        return self.client.post(
            reverse("admin:waste_collection_sellerpayment_changelist"),
            {"action": action, "_selected_action": [str(payment.pk)]},
            follow=True,
        )

    def test_driver_records_amount_from_snapshot_and_duplicate_is_unchanged(self):
        before = self.workflow_snapshot()
        result = record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "")
        self.assertEqual(result.outcome, SELLER_PAYMENT_RECORDED)
        payment = SellerPayment.objects.get(collection=self.collection)
        self.assertEqual((payment.amount, payment.seller_id, payment.payment_method, payment.transaction_reference, payment.payment_status), (Decimal("61.25"), self.seller.pk, "CASH", "", "PENDING_SELLER_CONFIRMATION"))
        duplicate = record_seller_payment(self.collection.pk, self.driver.pk, "UPI", "new-ref")
        payment.refresh_from_db()
        self.assertEqual(duplicate.outcome, SELLER_PAYMENT_DUPLICATE)
        self.assertEqual((payment.payment_method, payment.transaction_reference), ("CASH", ""))
        self.assertEqual(self.workflow_snapshot(), before)
        self.assertEqual(Inventory.objects.count(), 0)

    def test_form_trims_reference_and_requires_it_for_upi(self):
        cash_form = SellerPaymentForm({"payment_method": "CASH", "transaction_reference": " stale-upi-ref "})
        self.assertTrue(cash_form.is_valid())
        self.assertEqual(cash_form.cleaned_data["transaction_reference"], "")
        self.assertFalse(SellerPaymentForm({"payment_method": "UPI", "transaction_reference": "  "}).is_valid())
        long_reference = "324124124124"
        form = SellerPaymentForm({"payment_method": "UPI", "transaction_reference": f"  {long_reference}  ", "amount": "0", "payment_status": "PAID"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["transaction_reference"], long_reference)
        self.assertEqual(set(form.cleaned_data), {"payment_method", "transaction_reference"})
        self.assertFalse(SellerPaymentForm({"payment_method": "BANK", "transaction_reference": "x"}).is_valid())

    def test_driver_records_upi_reference_longer_than_ten_characters(self):
        reference = "324124124124"
        result = record_seller_payment(self.collection.pk, self.driver.pk, "UPI", reference)
        self.assertEqual(result.outcome, SELLER_PAYMENT_RECORDED)
        payment = SellerPayment.objects.get(collection=self.collection)
        self.assertEqual(payment.transaction_reference, reference)
        self.assertEqual(payment.payment_status, "PENDING_SELLER_CONFIRMATION")

    def test_driver_cash_payment_discards_unneeded_reference(self):
        result = record_seller_payment(
            self.collection.pk, self.driver.pk, "CASH", "stale-upi-reference"
        )
        self.assertEqual(result.outcome, SELLER_PAYMENT_RECORDED)
        payment = SellerPayment.objects.get(collection=self.collection)
        self.assertEqual(payment.transaction_reference, "")
        self.assertEqual(payment.payment_status, "PENDING_SELLER_CONFIRMATION")

    def test_recording_rechecks_ownership_states_offer_and_amount(self):
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk + 100, "UPI", "ref").outcome, SELLER_PAYMENT_NOT_FOUND)
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "UPI", " ").outcome, SELLER_PAYMENT_INELIGIBLE)
        self.pickup.request_status = "IN_PROGRESS"
        self.pickup.save(update_fields=("request_status",))
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "").outcome, SELLER_PAYMENT_STALE)
        self.pickup.request_status = "COMPLETED"
        self.pickup.save(update_fields=("request_status",))
        self.collection.total_amount = "0"
        self.collection.save(update_fields=("total_amount",))
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "").outcome, SELLER_PAYMENT_INELIGIBLE)
        self.assertFalse(SellerPayment.objects.exists())

    def test_recording_rejects_driver_collection_and_eligibility_mismatches(self):
        other = User.objects.create_user(email="pay-mismatch@example.com", name="Other", password="StrongPassword!123", phone="9876500110", role="DRIVER")
        self.collection.driver = other
        self.collection.save(update_fields=("driver",))
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "").outcome, SELLER_PAYMENT_INELIGIBLE)
        self.collection.driver = self.driver
        self.collection.warehouse_verification_status = "REJECTED"
        self.collection.save(update_fields=("driver", "warehouse_verification_status"))
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "").outcome, SELLER_PAYMENT_INELIGIBLE)
        self.collection.warehouse_verification_status = "PENDING"
        self.collection.seller_offer_status = "PENDING"
        self.collection.save(update_fields=("warehouse_verification_status", "seller_offer_status"))
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "").outcome, SELLER_PAYMENT_INELIGIBLE)
        self.assertFalse(SellerPayment.objects.exists())

    def test_driver_endpoint_is_post_only_and_ignores_forged_fields(self):
        client = self.client
        client.force_login(self.driver)
        url = reverse("driver-pickup-record-payment", args=[self.pickup.pk])
        self.assertEqual(client.get(url).status_code, 405)
        response = client.post(url, {"payment_method": "UPI", "transaction_reference": "ref", "amount": "0.01", "seller": self.driver.pk, "collection": self.collection.pk + 1, "payment_status": "PAID", "payment_date": "2000-01-01", "verified_by": self.driver.pk, "verified_at": "2000-01-01", "remarks": "forged"})
        self.assertEqual(response.status_code, 302)
        payment = SellerPayment.objects.get()
        self.assertEqual((payment.amount, payment.seller_id, payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at, payment.remarks), (Decimal("61.25"), self.seller.pk, "PENDING_SELLER_CONFIRMATION", None, None, None, ""))

    def test_driver_endpoint_rejects_anonymous_inactive_non_driver_staff_and_other_driver(self):
        url = reverse("driver-pickup-record-payment", args=[self.pickup.pk])
        payload = {"payment_method": "CASH", "transaction_reference": ""}
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.driver.status = "INACTIVE"
        self.driver.save(update_fields=("status",))
        self.client.force_login(self.driver)
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.driver.status = "ACTIVE"
        self.driver.save(update_fields=("status",))
        self.driver.is_staff = True
        self.driver.save(update_fields=("is_staff",))
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        other = User.objects.create_user(email="pay-other@example.com", name="Other", password="StrongPassword!123", phone="9876500103", role="DRIVER")
        self.client.force_login(other)
        self.assertEqual(self.client.post(url, payload).status_code, 404)
        seller_client = self.client
        seller_client.force_login(self.seller)
        self.assertEqual(seller_client.post(url, payload).status_code, 403)
        self.assertFalse(SellerPayment.objects.exists())

    def test_admin_verification_transitions_are_audited_and_terminal(self):
        User.objects.create_user(email="pay-nostaff@example.com", name="No Staff", password="StrongPassword!123", phone="9876500104", role="ADMIN")
        nostaff = User.objects.get(email="pay-nostaff@example.com")
        self.assertEqual(verify_seller_payment(1, nostaff.pk, "PAID").outcome, SELLER_PAYMENT_VERIFY_UNAUTHORIZED)
        admin_user = User.objects.create_user(email="pay-admin@example.com", name="Admin", password="StrongPassword!123", phone="9876500105", role="ADMIN", is_staff=True)
        change_permission = Permission.objects.get(content_type__app_label="waste_collection", codename="change_sellerpayment")
        admin_user.user_permissions.add(change_permission)
        payment = SellerPayment.objects.create(collection=self.collection, seller=self.seller, amount="61.25", payment_method="UPI", transaction_reference="ref")
        before = self.workflow_snapshot()
        paid = verify_seller_payment(payment.pk, admin_user.pk, "PAID")
        payment.refresh_from_db()
        self.assertEqual(paid.outcome, SELLER_PAYMENT_VERIFIED_PAID)
        self.assertEqual((payment.payment_status, payment.verified_by_id), ("PAID", admin_user.pk))
        self.assertIsNotNone(payment.payment_date)
        self.assertIsNotNone(payment.verified_at)
        self.assertNotEqual(self.workflow_snapshot(), before)
        self.collection.refresh_from_db()
        self.assertEqual(
            (self.collection.warehouse_verification_status, self.collection.collection_status),
            ("VERIFIED", "COMPLETED"),
        )
        self.assertEqual(Inventory.objects.get(collection=self.collection).available_quantity, self.collection.actual_weight)
        self.assertEqual(Inventory.objects.count(), 1)
        self.assertEqual(verify_seller_payment(payment.pk, admin_user.pk, "FAILED").outcome, SELLER_PAYMENT_VERIFY_STALE)
        self.assertEqual(verify_seller_payment(payment.pk, admin_user.pk, "PAID").outcome, SELLER_PAYMENT_VERIFY_STALE)

    def test_admin_failure_has_no_payment_date_and_non_admin_staff_is_denied(self):
        payment = SellerPayment.objects.create(collection=self.collection, seller=self.seller, amount="61.25", payment_method="CASH")
        staff = User.objects.create_user(email="pay-staff@example.com", name="Staff", password="StrongPassword!123", phone="9876500106", role="BUYER_ADMIN", is_staff=True, is_superuser=True)
        self.assertEqual(verify_seller_payment(payment.pk, staff.pk, "FAILED").outcome, SELLER_PAYMENT_VERIFY_UNAUTHORIZED)
        admin_user = User.objects.create_user(email="pay-admin-fail@example.com", name="Admin", password="StrongPassword!123", phone="9876500107", role="ADMIN", is_staff=True)
        admin_user.user_permissions.add(Permission.objects.get(content_type__app_label="waste_collection", codename="change_sellerpayment"))
        before = self.workflow_snapshot()
        result = verify_seller_payment(payment.pk, admin_user.pk, "FAILED")
        payment.refresh_from_db()
        self.assertEqual(result.outcome, SELLER_PAYMENT_VERIFIED_FAILED)
        self.assertEqual((payment.payment_status, payment.payment_date, payment.verified_by_id), ("FAILED", None, admin_user.pk))
        self.assertIsNotNone(payment.verified_at)
        self.assertEqual(self.workflow_snapshot(), before)
        self.assertEqual(Inventory.objects.count(), 0)
        self.assertEqual(verify_seller_payment(payment.pk, admin_user.pk, "PAID").outcome, SELLER_PAYMENT_VERIFY_STALE)

    def test_inactive_admin_and_invalid_outcome_cannot_verify(self):
        payment = SellerPayment.objects.create(collection=self.collection, seller=self.seller, amount="61.25", payment_method="CASH")
        inactive = User.objects.create_user(email="pay-inactive-admin@example.com", name="Admin", password="StrongPassword!123", phone="9876500108", role="ADMIN", is_staff=True, status="INACTIVE")
        inactive.user_permissions.add(Permission.objects.get(content_type__app_label="waste_collection", codename="change_sellerpayment"))
        self.assertEqual(verify_seller_payment(payment.pk, inactive.pk, "PAID").outcome, SELLER_PAYMENT_VERIFY_UNAUTHORIZED)
        admin_user = User.objects.create_user(email="pay-invalid-admin@example.com", name="Admin", password="StrongPassword!123", phone="9876500109", role="ADMIN", is_staff=True)
        admin_user.user_permissions.add(Permission.objects.get(content_type__app_label="waste_collection", codename="change_sellerpayment"))
        self.assertEqual(verify_seller_payment(payment.pk, admin_user.pk, "PENDING").outcome, "invalid")
        payment.refresh_from_db()
        self.assertEqual((payment.payment_status, payment.verified_by_id, payment.verified_at), ("PENDING_SELLER_CONFIRMATION", None, None))

    def test_registered_admin_paid_action_uses_verification_service_and_reports_success(self):
        payment = SellerPayment.objects.create(collection=self.collection, seller=self.seller, amount="61.25", payment_method="CASH")
        admin_user = self.make_admin_user()
        before = self.workflow_snapshot()
        with patch("waste_collection.admin.verify_seller_payment", wraps=verify_seller_payment) as verify:
            response = self.run_payment_admin_action(admin_user, "verify_selected_as_paid", payment)
        payment.refresh_from_db()
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(verify.call_args.args, (payment.pk, admin_user.pk, "PAID"))
        self.assertContains(response, "1 payment(s) verified as paid; 0 unchanged")
        self.assertEqual((payment.payment_status, payment.verified_by_id), ("PAID", admin_user.pk))
        self.assertIsNotNone(payment.payment_date)
        self.assertNotEqual(self.workflow_snapshot(), before)
        self.collection.refresh_from_db()
        self.assertEqual(
            (self.collection.warehouse_verification_status, self.collection.collection_status),
            ("VERIFIED", "COMPLETED"),
        )
        self.assertEqual(Inventory.objects.get(collection=self.collection).available_quantity, self.collection.actual_weight)
        self.assertEqual(Inventory.objects.count(), 1)

    def test_registered_admin_failed_action_reports_success_and_preserves_workflow_state(self):
        payment = SellerPayment.objects.create(collection=self.collection, seller=self.seller, amount="61.25", payment_method="CASH")
        admin_user = self.make_admin_user()
        before = self.workflow_snapshot()
        with patch("waste_collection.admin.verify_seller_payment", wraps=verify_seller_payment) as verify:
            response = self.run_payment_admin_action(admin_user, "mark_selected_as_failed", payment)
        payment.refresh_from_db()
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(verify.call_args.args, (payment.pk, admin_user.pk, "FAILED"))
        self.assertContains(response, "1 payment(s) marked as failed; 0 unchanged")
        self.assertEqual((payment.payment_status, payment.payment_date, payment.verified_by_id), ("FAILED", None, admin_user.pk))
        self.assertIsNotNone(payment.verified_at)
        self.assertEqual(self.workflow_snapshot(), before)
        self.assertEqual(Inventory.objects.count(), 0)

    def test_registered_admin_actions_reject_non_admin_and_inactive_admin(self):
        payment = SellerPayment.objects.create(collection=self.collection, seller=self.seller, amount="61.25", payment_method="CASH")
        for user in (
            self.make_admin_user(role="BUYER_ADMIN"),
            self.make_admin_user(status="INACTIVE"),
        ):
            with self.subTest(role=user.role, status=user.status):
                response = self.run_payment_admin_action(user, "verify_selected_as_paid", payment)
                payment.refresh_from_db()
                self.assertNotEqual(payment.payment_status, "PAID")
                self.assertIsNone(payment.verified_by_id)
                self.assertNotContains(response, "1 payment(s) verified as paid")

    def test_registered_admin_action_leaves_verified_payment_unchanged_and_reports_stale(self):
        admin_user = self.make_admin_user()
        payment = SellerPayment.objects.create(
            collection=self.collection, seller=self.seller, amount="61.25",
            payment_method="CASH", payment_status="FAILED",
            verified_by=admin_user, verified_at=timezone.now(),
        )
        before = (payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at)
        with patch("waste_collection.admin.verify_seller_payment", wraps=verify_seller_payment) as verify:
            response = self.run_payment_admin_action(admin_user, "verify_selected_as_paid", payment)
        payment.refresh_from_db()
        self.assertEqual(verify.call_count, 1)
        self.assertContains(response, "0 payment(s) verified as paid; 1 unchanged")
        self.assertEqual((payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at), before)

    def test_registered_admin_action_cannot_bypass_service_permission_and_transition_checks(self):
        admin_user = self.make_admin_user()
        payment = SellerPayment.objects.create(collection=self.collection, seller=self.seller, amount="61.25", payment_method="CASH")
        before = (payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at)
        with patch("waste_collection.admin.verify_seller_payment", return_value=SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_UNAUTHORIZED, payment.pk)) as verify:
            response = self.run_payment_admin_action(admin_user, "verify_selected_as_paid", payment)
        payment.refresh_from_db()
        verify.assert_called_once_with(payment.pk, admin_user.pk, "PAID")
        self.assertContains(response, "0 payment(s) verified as paid; 1 unchanged")
        self.assertEqual((payment.payment_status, payment.payment_date, payment.verified_by_id, payment.verified_at), before)


class SellerPaymentConcurrencyTests(TransactionTestCase):
    """Prove concurrent submissions serialize on PostgreSQL row locks."""
    reset_sequences = True

    def test_two_simultaneous_submissions_create_one_pending_payment(self):
        if connection.vendor != "postgresql":
            self.skipTest("select_for_update concurrency requires PostgreSQL")

        seller = User.objects.create_user(
            email="concurrent-payment-seller@example.com", name="Seller",
            password="StrongPassword!123", phone="9876500201", role="SELLER",
        )
        driver = User.objects.create_user(
            email="concurrent-payment-driver@example.com", name="Driver",
            password="StrongPassword!123", phone="9876500202", role="DRIVER",
        )
        material = Material.objects.create(material_name="Concurrent Payment Material")
        rate = MaterialRate.objects.create(
            material=material, quality_grade="A", age_band="",
            quality_criteria="Concurrency test rate", purchase_rate="24.50",
            selling_rate="30.00", status="ACTIVE",
        )
        pickup = PickupRequest.objects.create(
            seller=seller, material=material, estimated_weight="3.000",
            waste_photo="pickup_photos/concurrent-payment.jpg",
            pickup_address="Concurrency test address", preferred_date=date.today(),
            assigned_driver=driver, request_status="COMPLETED",
        )
        collection = Collection.objects.create(
            request=pickup, driver=driver, rate=rate, actual_weight="2.500",
            quality_grade="A", purchase_rate="24.50", total_amount="61.25",
            seller_offer_status="ACCEPTED", collection_status="WAREHOUSE_PENDING",
            warehouse_verification_status="PENDING",
        )

        worker_ready = [Event(), Event()]
        start_submissions = Event()
        worker_cleaned_up = [Event(), Event()]
        worker_backend_pids_captured = [None, None]
        worker_connections_closed = [False, False]

        def submit_payment(worker_index):
            close_old_connections()
            worker_connection = None
            try:
                worker_connection = connections["default"]
                worker_connection.ensure_connection()
                # Bound any unexpected database wait so executor shutdown cannot
                # leave this test hanging after its parent lock is released.
                with worker_connection.cursor() as cursor:
                    cursor.execute("SET statement_timeout = '25000ms'")
                worker_connection_id = id(worker_connection.connection)
                with worker_connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_backend_pid = cursor.fetchone()[0]
                worker_backend_pids_captured[worker_index] = worker_backend_pid
                worker_ready[worker_index].set()
                if not start_submissions.wait(timeout=10):
                    raise TimeoutError("Parent did not release the synchronized payment submissions.")
                result = record_seller_payment(collection.pk, driver.pk, "UPI", "concurrent-ref")
                return result, worker_connection_id, worker_backend_pid
            finally:
                try:
                    connections.close_all()
                finally:
                    worker_connections_closed[worker_index] = (
                        worker_connection is not None and worker_connection.connection is None
                    )
                    worker_cleaned_up[worker_index].set()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(submit_payment, index) for index in range(2)]
            contention_failure = None
            with transaction.atomic():
                PickupRequest.objects.select_for_update().get(pk=pickup.pk)
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    parent_backend_pid = cursor.fetchone()[0]

                ready_deadline = monotonic() + 10
                for index, ready in enumerate(worker_ready):
                    remaining = ready_deadline - monotonic()
                    if remaining <= 0 or not ready.wait(timeout=max(0, remaining)):
                        contention_failure = (
                            f"Worker {index} did not open its PostgreSQL connection and reach "
                            "the payment submission before the readiness timeout."
                        )
                        break

                if contention_failure is None:
                    # Both workers have separate connections and captured PIDs.
                    # Start their service calls only after the parent owns the row lock.
                    start_submissions.set()

                worker_backend_pids = list(worker_backend_pids_captured)

                if contention_failure is None and len(worker_backend_pids) != 2:
                    contention_failure = "Both worker PostgreSQL backend PIDs were not captured."

                if contention_failure is None:
                    lock_deadline = monotonic() + 10
                    blocking_pids = {}
                    blocking_paths = {}
                    while monotonic() < lock_deadline:
                        blocking_pids = {}

                        def find_parent_blocking_path(worker_backend_pid):
                            pending = [(worker_backend_pid, [worker_backend_pid])]
                            visited = set()
                            while pending:
                                blocked_pid, path = pending.pop(0)
                                if blocked_pid == parent_backend_pid:
                                    return path
                                if blocked_pid in visited:
                                    continue
                                visited.add(blocked_pid)
                                with connection.cursor() as cursor:
                                    cursor.execute("SELECT pg_blocking_pids(%s)", [blocked_pid])
                                    direct_blockers = cursor.fetchone()[0]
                                blocking_pids[blocked_pid] = direct_blockers
                                pending.extend(
                                    (blocker_pid, path + [blocker_pid])
                                    for blocker_pid in direct_blockers
                                    if blocker_pid not in visited
                                )
                            return None

                        blocking_paths = {
                            worker_backend_pid: find_parent_blocking_path(worker_backend_pid)
                            for worker_backend_pid in worker_backend_pids
                        }
                        if all(
                            path and path[-1] == parent_backend_pid
                            for path in blocking_paths.values()
                        ):
                            break
                        Event().wait(min(0.025, max(0, lock_deadline - monotonic())))
                    else:
                        contention_failure = (
                            "PostgreSQL did not report a blocking path from both payment worker "
                            f"backends to parent backend {parent_backend_pid} within 10 seconds; "
                            f"paths were {blocking_paths!r}, direct blockers were {blocking_pids!r}."
                        )

            # On any failure, release workers only after leaving the parent lock
            # transaction so they can finish and close their thread-local connections.
            start_submissions.set()

            # Collect both worker results even if one raises; this exposes every
            # thread exception (including database errors) in the test failure.
            results = []
            worker_errors = []
            for index, future in enumerate(futures):
                try:
                    results.append(future.result(timeout=30))
                except Exception as exc:
                    worker_errors.append(f"worker {index}: {type(exc).__name__}: {exc}")
            self.assertTrue(all(event.is_set() for event in worker_cleaned_up), "A worker did not complete connection cleanup.")
            self.assertTrue(all(worker_connections_closed), "A worker PostgreSQL connection remained open after cleanup.")
            self.assertFalse(worker_errors, "Unhandled payment worker exception(s): " + "; ".join(worker_errors))
            if contention_failure:
                self.fail(contention_failure)

        outcomes = [result.outcome for result, _connection_id, _backend_pid in results]
        worker_connection_ids = {connection_id for _result, connection_id, _backend_pid in results}
        worker_backend_pids = {backend_pid for _result, _connection_id, backend_pid in results}
        self.assertEqual(len(worker_connection_ids), 2)
        self.assertEqual(len(worker_backend_pids), 2)
        self.assertNotIn(parent_backend_pid, worker_backend_pids)
        self.assertEqual(outcomes.count(SELLER_PAYMENT_RECORDED), 1)
        self.assertEqual(
            sum(outcome in (SELLER_PAYMENT_DUPLICATE, SELLER_PAYMENT_STALE) for outcome in outcomes),
            1,
        )

        payments = SellerPayment.objects.filter(collection=collection)
        self.assertEqual(payments.count(), 1)
        payment = payments.get()
        self.assertEqual(
            (payment.amount, payment.seller_id, payment.payment_status),
            (Decimal("61.25"), seller.pk, "PENDING_SELLER_CONFIRMATION"),
        )


class SingleDriverPickupAssignmentTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email="single-seller@example.com", name="Seller", password="StrongPassword!123",
            phone="9876500301", role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="single-driver@example.com", name="Driver One", password="StrongPassword!123",
            phone="9876500302", role="DRIVER",
        )
        self.other_driver = User.objects.create_user(
            email="single-driver-two@example.com", name="Driver Two", password="StrongPassword!123",
            phone="9876500303", role="DRIVER",
        )
        self.material = Material.objects.create(material_name="Single Driver Material")
        self.pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight="10.000",
            waste_photo="pickup_photos/single-driver.jpg", pickup_address="Test address",
            preferred_date=date.today() + timedelta(days=1), workers_required=3,
        )

    def test_first_driver_accepts_and_second_cannot_accept_same_request(self):
        self.assertEqual(accept_pickup_request(self.pickup.pk, self.driver.pk).outcome, PICKUP_ASSIGNMENT_OK)
        self.assertEqual(accept_pickup_request(self.pickup.pk, self.other_driver.pk).outcome, "unavailable")
        self.assertEqual(accept_pickup_request(self.pickup.pk, self.driver.pk).outcome, PICKUP_ASSIGNMENT_DUPLICATE)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "ASSIGNED")
        self.assertEqual(self.pickup.assigned_driver_id, self.driver.pk)
        self.assertEqual(self.pickup.workers_required, 3)

    def test_assigned_driver_sees_worker_requirement_and_can_inspect(self):
        accept_pickup_request(self.pickup.pk, self.driver.pk)
        self.client.force_login(self.driver)
        assigned = self.client.get(reverse("driver-pickup-assigned-list"))
        self.assertContains(assigned, "Workers Required by Seller: 3")
        self.assertContains(assigned, f"Request #{self.pickup.pk} · {self.pickup.material.material_name}")
        self.assertNotContains(assigned, "\u00c2\u00b7")
        detail = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        self.assertContains(detail, "Workers Required by Seller")
        self.assertContains(detail, "You are responsible for arranging the required workers.")
        self.assertNotContains(detail, "Assigned Workers")
        started = self.client.post(reverse("driver-pickup-start", args=[self.pickup.pk]))
        self.assertEqual(started.status_code, 302)
        response = self.client.get(reverse("driver-pickup-inspect", args=[self.pickup.pk]))
        self.assertEqual(response.status_code, 200)

    def make_pickup(self, *, weight, preferred_date, address, material=None, driver=None, status="PENDING"):
        return PickupRequest.objects.create(
            seller=self.seller,
            material=material or self.material,
            estimated_weight=weight,
            waste_photo="pickup_photos/filter-test.jpg",
            pickup_address=address,
            preferred_date=preferred_date,
            assigned_driver=driver,
            request_status=status,
            workers_required=1,
        )

    def test_available_pickup_filters_combine_and_reset(self):
        target_date = date.today() + timedelta(days=4)
        other_material = Material.objects.create(material_name="Filter Plastic")
        matching = self.make_pickup(
            weight="12.500", preferred_date=target_date,
            address="Warehouse 411001 Pune", material=other_material,
        )
        self.make_pickup(
            weight="12.500", preferred_date=target_date,
            address="Warehouse 411002 Pune", material=other_material,
        )
        self.client.force_login(self.driver)
        url = reverse("driver-pickup-available-list")
        response = self.client.get(url, {
            "sort": "quantity_desc", "material": other_material.pk,
            "pickup_date": target_date.isoformat(), "min_quantity": "10",
            "max_quantity": "15", "location": "411001",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row.pk for row in response.context["pickups"]], [matching.pk])
        self.assertContains(response, f'value="{other_material.pk}" selected')
        self.assertContains(response, 'name="sort"')
        self.assertNotContains(response, 'name="pickup_date"')
        self.assertNotContains(response, 'name="location"')
        reset = self.client.get(url)
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.context["pickups"].count(), 3)

    def test_pickup_filter_forms_only_render_supported_controls(self):
        self.client.force_login(self.driver)
        available = self.client.get(reverse("driver-pickup-available-list"))
        assigned = self.client.get(reverse("driver-pickup-assigned-list"))

        def filter_form(response):
            rendered = response.content.decode()
            return rendered.split('<form class="driver-pickup-filters', 1)[1].split("</form>", 1)[0]

        available_form = filter_form(available)
        self.assertEqual(available_form.count("<select"), 2)
        self.assertIn('name="sort"', available_form)
        self.assertIn('name="material"', available_form)
        for unused_name in ("status", "pickup_date", "min_quantity", "max_quantity", "location"):
            self.assertNotIn(f'name="{unused_name}"', available_form)

        assigned_form = filter_form(assigned)
        self.assertEqual(assigned_form.count("<select"), 3)
        for supported_name in ("sort", "status", "material"):
            self.assertIn(f'name="{supported_name}"', assigned_form)
        for unused_name in ("pickup_date", "min_quantity", "max_quantity", "location"):
            self.assertNotIn(f'name="{unused_name}"', assigned_form)

    def test_available_pickup_sorting_is_validated_and_uses_expected_fields(self):
        oldest = self.make_pickup(
            weight="2.000", preferred_date=date.today() + timedelta(days=5),
            address="Oldest",
        )
        newest = self.make_pickup(
            weight="20.000", preferred_date=date.today() + timedelta(days=2),
            address="Newest",
        )
        self.client.force_login(self.driver)
        url = reverse("driver-pickup-available-list")
        orders = {
            "id_asc": [self.pickup.pk, oldest.pk, newest.pk],
            "id_desc": [newest.pk, oldest.pk, self.pickup.pk],
            "newest": [newest.pk, oldest.pk, self.pickup.pk],
            "oldest": [self.pickup.pk, oldest.pk, newest.pk],
            "quantity_asc": [oldest.pk, self.pickup.pk, newest.pk],
            "quantity_desc": [newest.pk, self.pickup.pk, oldest.pk],
            "pickup_earliest": [self.pickup.pk, newest.pk, oldest.pk],
            "pickup_latest": [oldest.pk, newest.pk, self.pickup.pk],
        }
        for sort, expected in orders.items():
            with self.subTest(sort=sort):
                response = self.client.get(url, {"sort": sort})
                self.assertEqual([row.pk for row in response.context["pickups"]], expected)
        invalid = self.client.get(url, {"sort": "request__seller__email"})
        self.assertEqual(invalid.context["sort"], "pickup_earliest")

    def test_assigned_pickup_status_and_location_filters_are_scoped_to_driver(self):
        in_progress = self.make_pickup(
            weight="25.000", preferred_date=date.today() + timedelta(days=3),
            address="Main road 400001", driver=self.driver, status="IN_PROGRESS",
        )
        self.make_pickup(
            weight="30.000", preferred_date=date.today() + timedelta(days=2),
            address="Main road 400002", driver=self.driver, status="COMPLETED",
        )
        self.make_pickup(
            weight="40.000", preferred_date=date.today() + timedelta(days=1),
            address="Main road 400001", driver=self.other_driver, status="IN_PROGRESS",
        )
        self.client.force_login(self.driver)
        response = self.client.get(reverse("driver-pickup-assigned-list"), {
            "status": "IN_PROGRESS", "location": "400001", "min_quantity": "20",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row.pk for row in response.context["pickups"]], [in_progress.pk])

    def test_seller_sees_worker_count_and_assigned_driver(self):
        accept_pickup_request(self.pickup.pk, self.driver.pk)
        self.client.force_login(self.seller)
        detail = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.assertContains(detail, "Workers Required")
        self.assertContains(detail, "Driver One")
        listing = self.client.get(reverse("seller_pickup_list"))
        self.assertContains(listing, "Workers Required: 3")

    def test_legacy_assigned_driver_with_pending_status_can_continue_pickup(self):
        self.pickup.assigned_driver = self.driver
        self.pickup.save(update_fields=("assigned_driver",))
        self.client.force_login(self.driver)
        listing = self.client.get(reverse("driver-pickup-assigned-list"))
        self.assertContains(listing, "Assigned")
        started = self.client.post(reverse("driver-pickup-start", args=[self.pickup.pk]))
        self.assertEqual(started.status_code, 302)
        self.pickup.refresh_from_db()
        self.assertEqual(self.pickup.request_status, "IN_PROGRESS")

    def test_inactive_or_non_driver_and_terminal_request_cannot_accept(self):
        self.other_driver.status = "INACTIVE"
        self.other_driver.save(update_fields=("status",))
        self.assertEqual(accept_pickup_request(self.pickup.pk, self.other_driver.pk).outcome, PICKUP_ASSIGNMENT_UNAUTHORIZED)
        self.assertEqual(accept_pickup_request(self.pickup.pk, self.seller.pk).outcome, PICKUP_ASSIGNMENT_UNAUTHORIZED)
        for status in ("CANCELLED", "REJECTED", "COMPLETED", "IN_PROGRESS", "ASSIGNED"):
            self.pickup.request_status = status
            self.pickup.save(update_fields=("request_status",))
            with self.subTest(status=status):
                self.assertNotEqual(accept_pickup_request(self.pickup.pk, self.other_driver.pk).outcome, PICKUP_ASSIGNMENT_OK)

class SellerPaymentReceiptConfirmationTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email="receipt-seller@example.com", name="Receipt Seller", password="StrongPassword!123",
            phone="9876500401", role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="receipt-driver@example.com", name="Receipt Driver", password="StrongPassword!123",
            phone="9876500402", role="DRIVER",
        )
        self.other_seller = User.objects.create_user(
            email="receipt-other@example.com", name="Other Seller", password="StrongPassword!123",
            phone="9876500403", role="SELLER",
        )
        self.material = Material.objects.create(material_name="Receipt Material")
        self.rate = MaterialRate.objects.create(
            material=self.material, quality_grade="A", quality_criteria="Test",
            purchase_rate="20.00", selling_rate="30.00",
        )
        self.pickup = PickupRequest.objects.create(
            seller=self.seller, material=self.material, estimated_weight="10.000",
            waste_photo="pickup_photos/receipt.jpg", pickup_address="Seller address",
            preferred_date=date.today(), workers_required=1, assigned_driver=self.driver,
            request_status="COMPLETED",
        )
        self.collection = Collection.objects.create(
            request=self.pickup, driver=self.driver, rate=self.rate, actual_weight="100.000",
            quality_grade="A", purchase_rate="20.00", total_amount="2000.00",
            seller_offer_status="ACCEPTED", collection_status="WAREHOUSE_PENDING",
            warehouse_verification_status="PENDING",
        )

    def make_payment(self, **overrides):
        values = dict(
            collection=self.collection, seller=self.seller, amount="2000.00",
            payment_method="UPI", transaction_reference="upi-ref-2000",
            submitted_by=self.driver, submitted_at=timezone.now(),
        )
        values.update(overrides)
        return SellerPayment.objects.create(**values)

    def test_warehouse_review_defers_inventory_until_seller_confirms_payment(self):
        admin_user = User.objects.create_user(
            email="receipt-warehouse-admin@example.com", name="Warehouse Admin",
            password="StrongPassword!123", phone="9876500413", role="ADMIN", is_staff=True,
        )
        admin_user.user_permissions.add(Permission.objects.get(
            content_type__app_label="waste_collection", codename="verify_warehouse_collection",
        ))
        self.assertEqual(approve_warehouse_collection(self.collection.pk, admin_user.pk).outcome, "approved")
        self.assertFalse(Inventory.objects.filter(collection=self.collection).exists())
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "").outcome,
                         SELLER_PAYMENT_RECORDED)
        payment = SellerPayment.objects.get(collection=self.collection)
        self.assertEqual(confirm_seller_payment_received(payment.pk, self.seller.pk).outcome,
                         SELLER_PAYMENT_CONFIRMED)
        self.assertEqual(Inventory.objects.filter(collection=self.collection).count(), 1)
        payment.refresh_from_db()
        self.collection.refresh_from_db()
        self.assertEqual(payment.payment_status, "PAID")
        self.assertEqual(self.collection.collection_status, "COMPLETED")

    def test_driver_submission_uses_offer_amount_and_is_waiting_for_seller(self):
        from .services import record_seller_payment
        self.assertEqual(
            record_seller_payment(self.collection.pk, self.driver.pk, "UPI", " ref-1 ").outcome,
            SELLER_PAYMENT_RECORDED,
        )
        payment = SellerPayment.objects.get(collection=self.collection)
        self.assertEqual(payment.amount, Decimal("2000.00"))
        self.assertEqual(payment.seller_id, self.seller.pk)
        self.assertEqual(payment.submitted_by_id, self.driver.pk)
        self.assertIsNotNone(payment.submitted_at)
        self.assertEqual(payment.payment_status, "PENDING_SELLER_CONFIRMATION")
        self.assertIsNone(payment.payment_date)
        self.assertEqual(record_seller_payment(self.collection.pk, self.driver.pk, "CASH", "").outcome, SELLER_PAYMENT_DUPLICATE)

    def test_seller_can_confirm_own_payment_once_and_other_seller_cannot(self):
        payment = self.make_payment()
        url = reverse("seller-payment-confirm-received", args=[payment.pk])
        self.client.force_login(self.other_seller)
        self.assertEqual(self.client.post(url).status_code, 404)
        payment.refresh_from_db()
        self.assertEqual(payment.payment_status, "PENDING_SELLER_CONFIRMATION")
        self.client.force_login(self.driver)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.seller)
        self.assertEqual(self.client.get(url).status_code, 405)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        self.assertEqual(payment.payment_status, "PAID")
        self.assertIsNotNone(payment.seller_confirmed_at)
        self.assertIsNotNone(payment.payment_date)
        self.assertEqual(confirm_seller_payment_received(payment.pk, self.seller.pk).outcome, "stale")
        self.collection.refresh_from_db()
        self.assertEqual(
            (self.collection.warehouse_verification_status, self.collection.collection_status),
            ("VERIFIED", "COMPLETED"),
        )
        self.assertEqual(
            Inventory.objects.get(collection=self.collection).available_quantity,
            Decimal("100.000"),
        )
        self.assertEqual(Inventory.objects.count(), 1)

    def test_seller_confirmation_updates_buyer_catalogue_quantity(self):
        payment = self.make_payment()
        self.client.force_login(self.seller)
        response = self.client.post(
            reverse("seller-payment-confirm-received", args=[payment.pk])
        )
        self.assertEqual(response.status_code, 302)
        catalogue = eligible_catalogue()
        matching = [item for item in catalogue if item["rate"].pk == self.rate.pk]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["available_quantity"], Decimal("100.000"))

        organization = BuyerOrganization.objects.create(
            company_name="Payment Confirmation Catalogue Buyer",
            company_email="payment-catalogue-buyer@example.com",
            company_phone="9876500411",
            company_address="Buyer warehouse",
            business_type="Recycler",
        )
        buyer = User.objects.create_user(
            email="payment-catalogue-manager@example.com",
            name="Catalogue Buyer",
            password="StrongPassword!123",
            phone="9876500412",
            role="BUYER_ADMIN",
            organization=organization,
        )
        self.client.force_login(buyer)
        catalogue_response = self.client.get(reverse("buyer-catalogue"))
        self.assertContains(catalogue_response, "Receipt Material")
        self.assertContains(catalogue_response, "100 kg")
        dashboard_response = self.client.get(reverse("buyer-dashboard"))
        self.assertNotContains(dashboard_response, "Available catalogue lines")
        self.assertNotContains(dashboard_response, "Eligible quantity")

    def test_reconciliation_restores_missing_paid_batch_once_from_actual_weight(self):
        payment = self.make_payment(
            payment_status="PAID",
            seller_confirmed_at=timezone.now(),
            payment_date=timezone.now(),
        )
        # Represents a historical paid record where inventory creation/status
        # synchronization did not complete. Warehouse approval is not required.
        self.assertEqual(self.collection.warehouse_verification_status, "PENDING")
        self.assertEqual(self.collection.collection_status, "WAREHOUSE_PENDING")

        self.assertTrue(reconcile_paid_collection_inventory(payment.pk))
        self.collection.refresh_from_db()
        batch = Inventory.objects.get(collection=self.collection)
        self.assertEqual(batch.available_quantity, Decimal("100.000"))
        self.assertEqual(batch.rate_id, self.rate.pk)
        self.assertEqual(
            (self.collection.warehouse_verification_status, self.collection.collection_status),
            ("VERIFIED", "COMPLETED"),
        )
        self.assertTrue(reconcile_paid_collection_inventory(payment.pk))
        self.assertEqual(Inventory.objects.filter(collection=self.collection).count(), 1)
        batch.refresh_from_db()
        self.assertEqual(batch.available_quantity, Decimal("100.000"))

    def test_inventory_failure_keeps_payment_pending_and_retry_succeeds(self):
        payment = self.make_payment()
        self.client.force_login(self.seller)
        with patch(
            "waste_collection.services.Inventory.objects.get_or_create",
            side_effect=DatabaseError("inventory unavailable"),
        ):
            response = self.client.post(
                reverse("seller-payment-confirm-received", args=[payment.pk])
            )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(any(
            "No payment confirmation was saved" in str(message)
            for message in get_messages(response.wsgi_request)
        ))
        payment.refresh_from_db()
        self.collection.refresh_from_db()
        self.assertEqual(payment.payment_status, "PENDING_SELLER_CONFIRMATION")
        self.assertIsNone(payment.seller_confirmed_at)
        self.assertEqual(
            (self.collection.warehouse_verification_status, self.collection.collection_status),
            ("PENDING", "WAREHOUSE_PENDING"),
        )
        self.assertFalse(Inventory.objects.exists())

        result = confirm_seller_payment_received(payment.pk, self.seller.pk)
        self.assertEqual(result.outcome, SELLER_PAYMENT_CONFIRMED)
        payment.refresh_from_db()
        self.assertEqual(payment.payment_status, "PAID")
        self.assertEqual(Inventory.objects.count(), 1)

    def test_disputed_admin_paid_resolution_adds_inventory_only_once(self):
        payment = self.make_payment(payment_status="DISPUTED")
        admin_user = User.objects.create_user(
            email="receipt-inventory-admin@example.com", name="Admin",
            password="StrongPassword!123", phone="9876500410", role="ADMIN",
            is_staff=True,
        )
        admin_user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="waste_collection",
                codename="change_sellerpayment",
            )
        )
        self.assertFalse(Inventory.objects.exists())
        self.assertEqual(
            verify_seller_payment(payment.pk, admin_user.pk, "PAID").outcome,
            SELLER_PAYMENT_VERIFIED_PAID,
        )
        self.assertEqual(Inventory.objects.count(), 1)
        self.assertEqual(
            verify_seller_payment(payment.pk, admin_user.pk, "PAID").outcome,
            SELLER_PAYMENT_VERIFY_STALE,
        )
        self.assertEqual(Inventory.objects.count(), 1)

    def test_seller_can_dispute_without_marking_payment_received_and_admin_can_resolve(self):
        payment = self.make_payment()
        self.client.force_login(self.seller)
        self.assertEqual(
            self.client.post(
                reverse("seller-payment-dispute", args=[payment.pk]),
                {"reason": "The transfer has not reached my account."},
            ).status_code,
            302,
        )
        payment.refresh_from_db()
        self.assertEqual(payment.payment_status, "DISPUTED")
        self.assertIsNone(payment.payment_date)
        self.assertEqual(payment.remarks, "The transfer has not reached my account.")
        self.assertFalse(Inventory.objects.exists())
        admin_user = User.objects.create_user(
            email="receipt-admin@example.com", name="Admin", password="StrongPassword!123",
            phone="9876500404", role="ADMIN", is_staff=True,
        )
        admin_user.user_permissions.add(
            Permission.objects.get(content_type__app_label="waste_collection", codename="change_sellerpayment")
        )
        self.assertEqual(verify_seller_payment(payment.pk, admin_user.pk, "FAILED").outcome, SELLER_PAYMENT_VERIFIED_FAILED)
        self.assertFalse(Inventory.objects.exists())

    def test_payment_history_and_pickup_detail_explain_money_direction(self):
        payment = self.make_payment()
        self.client.force_login(self.seller)
        history = self.client.get(reverse("seller-payment-history"))
        self.assertContains(history, "Money to receive")
        self.assertContains(history, "Confirm payment received")
        self.assertContains(history, "Report payment issue")
        detail = self.client.get(reverse("seller_pickup_detail", args=[self.pickup.pk]))
        self.assertContains(detail, "Confirm payment received")
        self.assertContains(detail, "Report a payment problem")
        self.assertContains(detail, "₹2,000.00")
        self.assertEqual(SellerPayment.objects.filter(pk=payment.pk).count(), 1)

    def test_receipt_is_available_after_confirmation_and_keeps_offer_rate_snapshot(self):
        payment = self.make_payment()
        self.client.force_login(self.seller)
        receipt_url = reverse("seller-payment-receipt", args=[payment.pk])

        self.assertEqual(self.client.get(receipt_url).status_code, 404)
        confirmed = self.client.post(
            reverse("seller-payment-confirm-received", args=[payment.pk])
        )
        self.assertEqual(confirmed.status_code, 302)

        response = self.client.get(receipt_url)
        self.assertEqual(response.status_code, 200)
        for expected in (
            "Bin2Buyer",
            f"B2B-SP-{payment.pk:08d}",
            "Receipt Seller",
            "receipt-seller@example.com",
            f"Request #{self.pickup.pk}",
            "Receipt Material",
            "100 kg",
            "20.00 / kg",
            "₹2,000.00",
            "UPI",
            "upi-ref-2000",
            "Receipt Driver",
            "Payment Received",
        ):
            with self.subTest(expected=expected):
                self.assertContains(response, expected)
        self.assertContains(response, "Print receipt")

        self.rate.purchase_rate = "99.00"
        self.rate.save(update_fields=("purchase_rate",))
        repeated = self.client.get(receipt_url)
        self.assertContains(repeated, "20.00 / kg")
        self.assertNotContains(repeated, "99.00 / kg")
        history = self.client.get(reverse("seller-payment-history"))
        self.assertContains(history, receipt_url)

    def test_another_seller_cannot_open_receipt_and_receipt_is_read_only(self):
        payment = self.make_payment(payment_status="PAID", payment_date=timezone.now())
        receipt_url = reverse("seller-payment-receipt", args=[payment.pk])

        self.client.force_login(self.other_seller)
        self.assertEqual(self.client.get(receipt_url).status_code, 404)
        self.assertEqual(self.client.post(receipt_url).status_code, 405)


class PickupAssignmentConcurrencyTests(TransactionTestCase):
    def test_concurrent_acceptance_assigns_exactly_one_driver(self):
        if connection.vendor != "postgresql":
            self.skipTest("select_for_update concurrency requires PostgreSQL")
        seller = User.objects.create_user(
            email="capacity-seller@example.com", name="Seller", password="StrongPassword!123",
            phone="9876500501", role="SELLER",
        )
        material = Material.objects.create(material_name="Capacity Material")
        pickup = PickupRequest.objects.create(
            seller=seller, material=material, estimated_weight="1.000",
            waste_photo="pickup_photos/capacity.jpg", pickup_address="Capacity address",
            preferred_date=date.today(), workers_required=3,
        )
        drivers = [
            User.objects.create_user(
                email=f"capacity-driver-{index}@example.com", name=f"Capacity Driver {index}",
                password="StrongPassword!123", phone=f"98765005{index:02d}", role="DRIVER",
            )
            for index in range(1, 6)
        ]
        barrier = Barrier(len(drivers))

        def accept(driver_id):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return accept_pickup_request(pickup.pk, driver_id).outcome
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=len(drivers)) as executor:
            outcomes = list(executor.map(accept, [driver.pk for driver in drivers]))
        self.assertEqual(outcomes.count(PICKUP_ASSIGNMENT_OK), 1)
        self.assertEqual(outcomes.count("unavailable"), 4)
        pickup.refresh_from_db()
        self.assertIsNotNone(pickup.assigned_driver_id)
