from datetime import date, timedelta
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from tempfile import TemporaryDirectory
from decimal import Decimal

from django.conf import settings
from django.contrib import admin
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
from .admin import InspectionResolutionFilter
from .forms import MAX_WASTE_PHOTO_SIZE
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
            "2.500 kg", "A", "Purchase rate per kg", "₹24.50 / kg",
            "Total offer amount", "₹61.25", "Pending", "Offer Pending",
            "Pickup Details", "Offer address", "Estimated weight",
        ):
            with self.subTest(expected=expected):
                self.assertContains(response, expected)
        self.assertContains(response, f'action="{self.decision_url("accept")}"')
        self.assertContains(response, f'action="{self.decision_url("decline")}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"', count=2)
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
            "Driver Flow Paper", "2.500 kg", "A", "24.50", "61.25",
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
        self.assertContains(response, "Warehouse verification and seller payment are still pending.")
        self.assertNotContains(response, "Confirm material collected")
        self.assertNotContains(response, reverse("driver-pickup-confirm-collection", args=[self.pickup.pk]))

    def test_other_driver_cannot_access_assigned_pickup_detail(self):
        self.make_accepted_offer()
        self.client.force_login(self.other_driver)
        response = self.client.get(reverse("driver-pickup-assigned-detail", args=[self.pickup.pk]))
        self.assertEqual(response.status_code, 404)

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
        self.assertContains(detail, "Private pickup address")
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
        self.assertContains(response, "pricing information is incomplete")
        self.assertNotContains(response, "Offered amount")

    def test_one_active_matching_rate_generates_offer_and_keeps_pickup_in_progress(self):
        rate = self.make_rate(purchase_rate="24.50")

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

    def test_inactive_rate_is_ignored_and_inspection_is_preserved(self):
        self.make_rate(status="INACTIVE")

        self.submit_inspection()

        collection = Collection.objects.get(request=self.pickup)
        self.assertEqual(collection.collection_status, "INSPECTED")
        self.assertIsNone(collection.rate)
        self.assertIsNone(collection.purchase_rate)
        self.assertIsNone(collection.total_amount)
        self.assertTrue(collection.inspection_photo.name)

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
