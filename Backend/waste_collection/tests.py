from datetime import date, timedelta
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from PIL import Image

from materials.models import Material
from .forms import MAX_WASTE_PHOTO_SIZE
from .models import Collection, PickupRequest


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
        self.assertContains(response, "Inspection and Offer Information")
        self.assertContains(response, "0.875 kg")
        self.assertContains(response, "24.50")
        self.assertContains(response, "21.44")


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
        self.assertContains(response, "No rate or offer has been calculated or approved.")
        self.assertNotContains(response, "Offered amount")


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
