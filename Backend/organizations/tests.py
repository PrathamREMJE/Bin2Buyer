from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from materials.models import Material, MaterialRate
from orders.models import BuyerOrder, BuyerPayment, Delivery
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
        self.other_manager = User.objects.create_user(
            email="other-org-manager@example.com", name="Other Organisation Manager",
            password="StrongPassword!123", phone="9876500009",
            role="BUYER_MANAGER", organization=self.other_organization,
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

    def test_buyer_admin_can_deactivate_own_manager_and_manager_access_is_revoked(self):
        material = Material.objects.create(material_name="Manager History Material", status="ACTIVE")
        rate = MaterialRate.objects.create(
            material=material, quality_grade="A", quality_criteria="Clean",
            purchase_rate="10.00", selling_rate="12.00", status="ACTIVE",
        )
        historical_order = BuyerOrder.objects.create(
            organization=self.organization, requested_by=self.manager, rate=rate,
            requested_quantity="1.000", delivery_address="History-preserving test address",
        )
        driver = User.objects.create_user(
            email="history-driver@example.com", name="History Driver",
            password="StrongPassword!123", phone="9876500011", role="DRIVER",
        )
        historical_delivery = Delivery.objects.create(order=historical_order, driver=driver)
        historical_payment = BuyerPayment.objects.create(
            order=historical_order, organization=self.organization, paid_by=self.manager,
            amount="12.00", payment_method="UPI", payment_status="PAID",
        )
        client = Client()
        client.force_login(self.admin)
        dashboard = client.get(reverse("buyer-dashboard"))
        remove_url = reverse("buyer-manager-remove", args=[self.manager.pk])
        self.assertContains(dashboard, self.manager.name)
        self.assertContains(dashboard, "Remove Manager")
        self.assertContains(dashboard, f"Remove manager access for {self.manager.name}?")
        self.assertContains(dashboard, remove_url)

        manager_client = Client()
        manager_client.force_login(self.manager)
        self.assertEqual(manager_client.get(reverse("buyer-dashboard")).status_code, 200)

        response = client.post(remove_url, follow=True)

        self.assertEqual(response.redirect_chain, [(reverse("buyer-dashboard"), 302)])
        self.assertContains(response, "manager access was removed")
        self.manager.refresh_from_db()
        self.assertEqual(self.manager.status, "INACTIVE")
        self.assertEqual(self.manager.role, "BUYER_MANAGER")
        self.assertEqual(self.manager.organization, self.organization)
        self.assertTrue(User.objects.filter(pk=self.manager.pk).exists())
        self.assertEqual(BuyerOrder.objects.get(pk=historical_order.pk).requested_by_id, self.manager.pk)
        self.assertEqual(Delivery.objects.get(pk=historical_delivery.pk).order_id, historical_order.pk)
        self.assertEqual(BuyerPayment.objects.get(pk=historical_payment.pk).paid_by_id, self.manager.pk)
        self.assertTrue(User.objects.filter(pk=self.other_manager.pk, status="ACTIVE").exists())
        revoked_response = manager_client.get(reverse("buyer-dashboard"))
        self.assertIn(revoked_response.status_code, (302, 403))
        self.assertNotEqual(revoked_response.status_code, 200)

        manager_client.logout()
        login_response = manager_client.post(reverse("login"), {
            "email": self.manager.email,
            "password": "StrongPassword!123",
        })
        self.assertEqual(login_response.status_code, 200)
        self.assertContains(login_response, "Your account is inactive")

    def test_manager_removal_is_post_only_and_scoped_to_admin_organization(self):
        client = Client()
        client.force_login(self.admin)
        own_url = reverse("buyer-manager-remove", args=[self.manager.pk])
        other_url = reverse("buyer-manager-remove", args=[self.other_manager.pk])

        self.assertEqual(client.get(own_url).status_code, 405)
        self.assertEqual(client.post(other_url).status_code, 404)
        self.manager.refresh_from_db()
        self.other_manager.refresh_from_db()
        self.assertEqual(self.manager.status, "ACTIVE")
        self.assertEqual(self.other_manager.status, "ACTIVE")

        for user in (self.manager, self.seller, self.inactive_admin, self.inactive_org_admin):
            client.force_login(user)
            with self.subTest(user=user.email):
                self.assertIn(client.post(own_url).status_code, (302, 403))
        self.manager.refresh_from_db()
        self.assertEqual(self.manager.status, "ACTIVE")
