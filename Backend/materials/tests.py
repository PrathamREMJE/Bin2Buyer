from datetime import date
from decimal import Decimal

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .admin import MaterialRateAdminForm
from .models import Material, MaterialRate
from waste_collection.models import Collection, PickupRequest


User = get_user_model()


class MaterialRateConstraintTests(TestCase):
    def setUp(self):
        self.material = Material.objects.create(material_name="Rate Constraint Test Material")

    def make_rate(self, *, status="ACTIVE", age_band=""):
        return MaterialRate.objects.create(
            material=self.material,
            quality_grade="A",
            age_band=age_band,
            quality_criteria="Test criteria",
            purchase_rate="10.00",
            selling_rate="15.00",
            status=status,
        )

    def test_active_rate_uniqueness_ignores_age_band(self):
        self.make_rate(age_band="Band One")

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_rate(age_band="Band Two")

    def test_purchase_rate_must_be_positive_at_model_and_database_boundaries(self):
        for invalid_rate in ("0.00", "-0.01"):
            with self.subTest(purchase_rate=invalid_rate):
                rate = MaterialRate(
                    material=self.material,
                    quality_grade="A",
                    quality_criteria="Test criteria",
                    purchase_rate=invalid_rate,
                    selling_rate="15.00",
                )
                with self.assertRaises(ValidationError):
                    rate.full_clean()
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        rate.save(force_insert=True)

    def test_deactivation_allows_replacement_and_preserves_collection_snapshots(self):
        old_rate = self.make_rate(age_band="Old band")
        seller = User.objects.create_user(
            email="rate-snapshot-seller@example.com",
            name="Seller",
            password="StrongPassword!123",
            phone="9876500001",
            role="SELLER",
        )
        driver = User.objects.create_user(
            email="rate-snapshot-driver@example.com",
            name="Driver",
            password="StrongPassword!123",
            phone="9876500002",
            role="DRIVER",
        )
        pickup = PickupRequest.objects.create(
            seller=seller,
            material=self.material,
            estimated_weight="2.500",
            waste_photo="pickup_photos/rate-snapshot.jpg",
            pickup_address="Test address",
            preferred_date=date.today(),
            assigned_driver=driver,
            request_status="IN_PROGRESS",
        )
        collection = Collection.objects.create(
            request=pickup,
            driver=driver,
            rate=old_rate,
            actual_weight="2.500",
            quality_grade="A",
            purchase_rate="10.00",
            total_amount="25.00",
            seller_offer_status="PENDING",
            collection_status="OFFER_PENDING",
        )

        old_rate.status = "INACTIVE"
        old_rate.save(update_fields=("status",))
        replacement = self.make_rate(age_band="Replacement band")

        collection.refresh_from_db()
        self.assertEqual(replacement.material_id, old_rate.material_id)
        self.assertEqual(replacement.quality_grade, old_rate.quality_grade)
        self.assertEqual(collection.rate_id, old_rate.pk)
        self.assertEqual(collection.purchase_rate, Decimal("10.00"))
        self.assertEqual(collection.total_amount, Decimal("25.00"))


class MaterialRateAdminTests(TestCase):
    def setUp(self):
        self.material = Material.objects.create(material_name="Rate Admin Test Material")
        self.admin_user = User.objects.create_superuser(
            email="material-admin@example.com",
            name="Material Admin",
            password="StrongPassword!123",
            phone="9876500010",
        )
        self.client.force_login(self.admin_user)
        self.client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = self.client.cookies[
            settings.SESSION_COOKIE_NAME
        ].value
        self.request_factory = RequestFactory()
        self.model_admin = admin.site._registry[MaterialRate]

    def make_rate(self, *, grade="A", status="ACTIVE", age_band="Band A"):
        return MaterialRate.objects.create(
            material=self.material,
            quality_grade=grade,
            age_band=age_band,
            quality_criteria="Clean, sorted material for admin test",
            purchase_rate="10.00",
            selling_rate="15.00",
            status=status,
        )

    def test_rate_changelist_displays_terms_and_exposes_useful_filters(self):
        rate = self.make_rate()
        url = reverse("admin:materials_materialrate_changelist")

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Band A")
        self.assertContains(response, "Clean, sorted material for admin test")
        self.assertContains(response, "10.00")
        self.assertContains(response, "15.00")
        self.assertEqual(
            tuple(self.model_admin.get_list_filter(self.request_factory.get(url))),
            ("material", "quality_grade", "status"),
        )
        filtered = self.client.get(url, {"quality_grade__exact": "B"})
        self.assertNotContains(filtered, rate.quality_criteria)

    def test_used_rate_terms_are_read_only_but_status_remains_editable(self):
        rate = self.make_rate()
        seller = User.objects.create_user(
            email="used-rate-seller@example.com",
            name="Seller",
            password="StrongPassword!123",
            phone="9876500011",
            role="SELLER",
        )
        driver = User.objects.create_user(
            email="used-rate-driver@example.com",
            name="Driver",
            password="StrongPassword!123",
            phone="9876500012",
            role="DRIVER",
        )
        pickup = PickupRequest.objects.create(
            seller=seller,
            material=self.material,
            estimated_weight="1.000",
            waste_photo="pickup_photos/used-rate.jpg",
            pickup_address="Admin test address",
            preferred_date=date.today(),
            assigned_driver=driver,
            request_status="IN_PROGRESS",
        )
        Collection.objects.create(
            request=pickup,
            driver=driver,
            rate=rate,
            actual_weight="1.000",
            quality_grade="A",
            purchase_rate="10.00",
            total_amount="10.00",
            collection_status="OFFER_PENDING",
        )
        request = self.request_factory.get("/admin/materials/materialrate/")
        request.user = self.admin_user

        readonly_fields = self.model_admin.get_readonly_fields(request, rate)

        for field in self.model_admin.historical_rate_fields:
            with self.subTest(field=field):
                self.assertIn(field, readonly_fields)
        self.assertIn("created_at", readonly_fields)
        self.assertIn("updated_at", readonly_fields)
        self.assertNotIn("status", readonly_fields)

    def test_duplicate_active_rate_has_friendly_form_error(self):
        self.make_rate()
        form = MaterialRateAdminForm(
            data={
                "material": self.material.pk,
                "quality_grade": "A",
                "age_band": "Band B",
                "quality_criteria": "Another criteria",
                "purchase_rate": "11.00",
                "selling_rate": "16.00",
                "status": "ACTIVE",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn(
            "Deactivate that rate before creating or activating a replacement.",
            " ".join(form.non_field_errors()),
        )

    def test_admin_rejects_zero_or_negative_purchase_rate(self):
        for invalid_rate in ("0.00", "-0.01"):
            with self.subTest(purchase_rate=invalid_rate):
                form = MaterialRateAdminForm(
                    data={
                        "material": self.material.pk,
                        "quality_grade": "A",
                        "age_band": "Band B",
                        "quality_criteria": "Another criteria",
                        "purchase_rate": invalid_rate,
                        "selling_rate": "16.00",
                        "status": "ACTIVE",
                    }
                )
                self.assertFalse(form.is_valid())
                self.assertIn("purchase_rate", form.errors)

    def test_admin_can_create_replacement_after_deactivating_old_rate(self):
        old_rate = self.make_rate()
        old_rate.status = "INACTIVE"
        old_rate.save(update_fields=("status",))
        form = MaterialRateAdminForm(
            data={
                "material": self.material.pk,
                "quality_grade": "A",
                "age_band": "Replacement band",
                "quality_criteria": "Replacement terms",
                "purchase_rate": "12.00",
                "selling_rate": "18.00",
                "status": "ACTIVE",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        replacement = form.save()
        self.assertEqual(replacement.status, "ACTIVE")
        self.assertEqual(old_rate.status, "INACTIVE")
