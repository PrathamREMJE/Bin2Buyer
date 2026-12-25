from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import BuyerOrganization


User = get_user_model()


class BuyerOrganizationManagerTests(TestCase):
    def setUp(self):
        self.organization = BuyerOrganization.objects.create(
            company_name="GreenPack Pvt Ltd",
            company_email="greenpack@example.com",
            company_phone="9876500001",
            company_address="Ahmedabad",
            business_type="Recycler",
            status="ACTIVE",
        )
        self.other_organization = BuyerOrganization.objects.create(
            company_name="Other Recyclers",
            company_email="other@example.com",
            company_phone="9876500002",
            company_address="Surat",
            business_type="Recycler",
            status="ACTIVE",
        )
        self.admin = User.objects.create_user(
            email="org-admin@example.com", name="Organisation Admin",
            password="StrongPassword!123", phone="9876500003",
            role="BUYER_ADMIN", organization=self.organization,
        )
        self.manager = User.objects.create_user(
            email="org-manager@example.com", name="Organisation Manager",
            password="StrongPassword!123", phone="9876500004",
            role="BUYER_MANAGER", organization=self.organization,
        )
        self.seller = User.objects.create_user(
            email="org-seller@example.com", name="Seller",
            password="StrongPassword!123", phone="9876500005",
            role="SELLER",
        )
        self.inactive_admin = User.objects.create_user(
            email="inactive-admin@example.com", name="Inactive Admin",
            password="StrongPassword!123", phone="9876500006",
            role="BUYER_ADMIN", organization=self.organization, status="INACTIVE",
        )
        self.inactive_org = BuyerOrganization.objects.create(
            company_name="Inactive Organisation",
            company_email="inactive-org@example.com",
            company_phone="9876500007",
            company_address="Rajkot",
            business_type="Recycler",
            status="INACTIVE",
        )
        self.inactive_org_admin = User.objects.create_user(
            email="inactive-org-admin@example.com", name="Inactive Org Admin",
            password="StrongPassword!123", phone="9876500008",
            role="BUYER_ADMIN", organization=self.inactive_org,
        )

    def test_buyer_admin_can_create_manager_in_own_organization(self):
        client = Client()
        client.force_login(self.admin)
        response = client.post(reverse("buyer-manager-create"), {
            "name": "New Team Manager",
            "email": "new-manager@example.com",
            "phone": "9876500010",
            "password": "StrongPassword!123",
            "confirm_password": "StrongPassword!123",
            "role": "BUYER_ADMIN",
            "status": "INACTIVE",
            "organization": self.other_organization.organization_id,
        })
        self.assertRedirects(response, reverse("buyer-dashboard"))
        manager = User.objects.get(email="new-manager@example.com")
        self.assertEqual(manager.role, "BUYER_MANAGER")
        self.assertEqual(manager.organization, self.organization)
        self.assertEqual(manager.status, "ACTIVE")

    def test_manager_cannot_create_manager(self):
        client = Client()
        client.force_login(self.manager)
        response = client.get(reverse("buyer-manager-create"))
        self.assertEqual(response.status_code, 403)

    def test_seller_and_inactive_buyers_cannot_create_manager(self):
        client = Client()
        for user in (self.seller, self.inactive_admin, self.inactive_org_admin):
            client.force_login(user)
            with self.subTest(user=user.email):
                self.assertIn(
                    client.get(reverse("buyer-manager-create")).status_code,
                    (403, 302),
                )

    def test_manager_email_name_password_and_phone_are_validated(self):
        client = Client()
        client.force_login(self.admin)
        response = client.post(reverse("buyer-manager-create"), {
            "name": "",
            "email": self.admin.email,
            "phone": "123",
            "password": "short",
            "confirm_password": "different",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required.")
        self.assertContains(response, "already exists")
        self.assertContains(response, "valid 10-digit")
