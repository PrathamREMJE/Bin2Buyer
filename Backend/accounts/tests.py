import re

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from organizations.models import BuyerOrganization

User = get_user_model()


def extract_csrf(response):
    match = re.search(
        r'name=["\']csrfmiddlewaretoken["\']\s+value=["\']([^"\']+)["\']',
        response.content.decode("utf-8"),
    )
    return match.group(1) if match else ""


class AuthenticationIsolationTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            email="admin@bin2buyer.in",
            name="Platform Admin",
            password="StrongPassword!123",
            phone="9876543210",
        )
        self.seller_user = User.objects.create_user(
            email="seller@bin2buyer.in",
            name="Asha Seller",
            password="StrongPassword!123",
            phone="9876543211",
            role="SELLER",
        )
        self.buyer_org = BuyerOrganization.objects.create(
            company_name="EcoLoop Packaging",
            company_email="buyer@bin2buyer.in",
            company_phone="9876543212",
            company_address="Plot 14, Industrial Area, Pune",
            business_type="Manufacturer",
        )
        self.buyer_user = User.objects.create_user(
            email="buyer@bin2buyer.in",
            name="Rohan Buyer",
            password="StrongPassword!123",
            phone="9876543212",
            role="BUYER_ADMIN",
            organization=self.buyer_org,
        )

    def test_admin_login_does_not_authenticate_public_site(self):
        client = Client(enforce_csrf_checks=True)
        login_page = client.get("/admin/login/")
        self.assertEqual(login_page.status_code, 200)

        resp = client.post(
            "/admin/login/",
            {
                "csrfmiddlewaretoken": extract_csrf(login_page),
                "username": self.admin_user.email,
                "password": "StrongPassword!123",
                "next": "/admin/",
            },
            follow=False,
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("b2b_admin_sessionid", client.cookies)
        self.assertNotIn("b2b_public_sessionid", client.cookies)

        admin_home = client.get("/admin/")
        self.assertEqual(admin_home.status_code, 200)
        self.assertTrue(admin_home.wsgi_request.user.is_authenticated)

        public_home = client.get(reverse("home"))
        self.assertEqual(public_home.status_code, 200)
        self.assertFalse(public_home.wsgi_request.user.is_authenticated)

    def test_public_login_does_not_authenticate_admin_panel(self):
        client = Client(enforce_csrf_checks=True)
        login_page = client.get(reverse("login"))

        resp = client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": extract_csrf(login_page),
                "email": self.seller_user.email,
                "password": "StrongPassword!123",
            },
            follow=False,
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], reverse("seller-dashboard"))
        self.assertIn("b2b_public_sessionid", client.cookies)
        self.assertNotIn("b2b_admin_sessionid", client.cookies)

        public_home = client.get(reverse("home"))
        self.assertTrue(public_home.wsgi_request.user.is_authenticated)

        admin_home = client.get("/admin/")
        self.assertEqual(admin_home.status_code, 302)
        self.assertIn("/admin/login/", admin_home["Location"])
        self.assertFalse(admin_home.wsgi_request.user.is_authenticated)

    def test_admin_and_public_logouts_are_independent(self):
        client = Client(enforce_csrf_checks=True)

        admin_login_page = client.get("/admin/login/")
        client.post(
            "/admin/login/",
            {
                "csrfmiddlewaretoken": extract_csrf(admin_login_page),
                "username": self.admin_user.email,
                "password": "StrongPassword!123",
                "next": "/admin/",
            },
        )
        public_login_page = client.get(reverse("login"))
        client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": extract_csrf(public_login_page),
                "email": self.seller_user.email,
                "password": "StrongPassword!123",
            },
        )

        admin_page = client.get("/admin/")
        public_page = client.get(reverse("home"))
        self.assertTrue(admin_page.wsgi_request.user.is_authenticated)
        self.assertTrue(public_page.wsgi_request.user.is_authenticated)

        admin_logout = client.post(
            "/admin/logout/",
            {"csrfmiddlewaretoken": extract_csrf(admin_page)},
        )
        self.assertEqual(admin_logout.status_code, 200)
        self.assertEqual(client.get("/admin/").status_code, 302)
        self.assertTrue(client.get(reverse("home")).wsgi_request.user.is_authenticated)

        admin_login_page2 = client.get("/admin/login/")
        client.post(
            "/admin/login/",
            {
                "csrfmiddlewaretoken": extract_csrf(admin_login_page2),
                "username": self.admin_user.email,
                "password": "StrongPassword!123",
                "next": "/admin/",
            },
        )
        public_page2 = client.get(reverse("home"))
        public_logout = client.post(
            reverse("logout"),
            {"csrfmiddlewaretoken": extract_csrf(public_page2)},
        )
        self.assertEqual(public_logout.status_code, 302)
        self.assertFalse(client.get(reverse("home")).wsgi_request.user.is_authenticated)
        self.assertEqual(client.get("/admin/").status_code, 200)
        self.assertTrue(client.get("/admin/").wsgi_request.user.is_authenticated)

    def test_seller_and_buyer_cannot_access_admin(self):
        for user in (self.seller_user, self.buyer_user):
            client = Client(enforce_csrf_checks=True)
            login_page = client.get("/admin/login/")
            resp = client.post(
                "/admin/login/",
                {
                    "csrfmiddlewaretoken": extract_csrf(login_page),
                    "username": user.email,
                    "password": "StrongPassword!123",
                    "next": "/admin/",
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(client.get("/admin/").status_code, 302)

    def test_admin_user_blocked_from_public_login_form(self):
        client = Client(enforce_csrf_checks=True)
        login_page = client.get(reverse("login"))
        resp = client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": extract_csrf(login_page),
                "email": self.admin_user.email,
                "password": "StrongPassword!123",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Invalid email or password.")
        self.assertNotContains(resp, "/admin/")
        self.assertFalse(resp.wsgi_request.user.is_authenticated)


class PublicAuthAndDashboardTests(TestCase):
    def setUp(self):
        self.seller_user = User.objects.create_user(
            email="existing_seller@bin2buyer.in",
            name="Existing Seller",
            password="StrongPassword!123",
            phone="9876543210",
            role="SELLER",
        )
        self.inactive_user = User.objects.create_user(
            email="inactive@bin2buyer.in",
            name="Inactive User",
            password="StrongPassword!123",
            phone="9876543219",
            role="SELLER",
            status="INACTIVE",
        )
        self.org = BuyerOrganization.objects.create(
            company_name="GreenCycle Industries",
            company_email="existing_buyer@bin2buyer.in",
            company_phone="9876543215",
            company_address="Sector 5, Bengaluru",
            business_type="Recycler",
        )
        self.buyer_user = User.objects.create_user(
            email="existing_buyer@bin2buyer.in",
            name="Existing Buyer",
            password="StrongPassword!123",
            phone="9876543215",
            role="BUYER_ADMIN",
            organization=self.org,
        )

    def test_seller_registration_success(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("register"))
        resp = client.post(
            reverse("register"),
            {
                "csrfmiddlewaretoken": extract_csrf(page),
                "account_type": "individual",
                "first_name": "Meera",
                "last_name": "Nair",
                "email": "meera@example.com",
                "phone": "98765 01234",
                "password": "StrongPassword!99",
                "confirm_password": "StrongPassword!99",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertRedirects(resp, reverse("seller-dashboard"))
        user = User.objects.get(email="meera@example.com")
        self.assertEqual(user.role, "SELLER")
        self.assertEqual(user.phone, "9876501234")
        self.assertContains(resp, "Seller Dashboard")

    def test_buyer_registration_success_and_dashboard_org_display(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("register") + "?type=business")
        resp = client.post(
            reverse("register"),
            {
                "csrfmiddlewaretoken": extract_csrf(page),
                "account_type": "business",
                "first_name": "Vikram",
                "last_name": "Patel",
                "organisation_name": "Apex Recyclers",
                "business_type": "Recycler",
                "company_address": "12 Industrial Estate, Ahmedabad",
                "email": "vikram@apexrecyclers.in",
                "phone": "9123456789",
                "password": "StrongPassword!99",
                "confirm_password": "StrongPassword!99",
                "authorized": "on",
            },
            follow=True,
        )
        self.assertRedirects(resp, reverse("buyer-dashboard"))
        user = User.objects.get(email="vikram@apexrecyclers.in")
        self.assertEqual(user.role, "BUYER_ADMIN")
        self.assertIsNotNone(user.organization)
        self.assertEqual(user.organization.company_name, "Apex Recyclers")
        self.assertContains(resp, "Apex Recyclers")

    def test_registration_validation_errors_and_no_password_repopulation(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("register"))
        resp = client.post(
            reverse("register"),
            {
                "csrfmiddlewaretoken": extract_csrf(page),
                "account_type": "individual",
                "first_name": "Meera",
                "last_name": "",
                "email": self.seller_user.email,
                "phone": "12345",
                "password": "short",
                "confirm_password": "mismatch_password",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Please enter your last name.")
        self.assertContains(resp, "An account with this email already exists. Please log in instead.")
        self.assertContains(resp, "Enter a valid 10-digit mobile number.")
        self.assertContains(resp, "Password must contain at least 8 characters.")
        # Preserve non-sensitive fields, never repopulate password fields
        self.assertContains(resp, 'value="Meera"')
        self.assertNotContains(resp, 'value="short"')
        self.assertNotContains(resp, 'value="mismatch_password"')

        # Password mismatch when password meets minimum length
        resp_mismatch = client.post(
            reverse("register"),
            {
                "csrfmiddlewaretoken": extract_csrf(resp),
                "account_type": "individual",
                "first_name": "Meera",
                "last_name": "Nair",
                "email": "newmeera@example.com",
                "phone": "9876543210",
                "password": "StrongPassword!123",
                "confirm_password": "DifferentPassword!123",
            },
        )
        self.assertEqual(resp_mismatch.status_code, 200)
        self.assertContains(resp_mismatch, "Both passwords must match.")
        self.assertNotContains(resp_mismatch, 'value="StrongPassword!123"')
        self.assertNotContains(resp_mismatch, 'value="DifferentPassword!123"')

    def test_buyer_registration_requires_org_details(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("register"))
        resp = client.post(
            reverse("register"),
            {
                "csrfmiddlewaretoken": extract_csrf(page),
                "account_type": "business",
                "first_name": "Kiran",
                "last_name": "Desai",
                "email": "kiran@business.in",
                "phone": "9876543222",
                "password": "StrongPassword!99",
                "confirm_password": "StrongPassword!99",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Please enter your registered or commonly used organisation name.")
        self.assertContains(resp, "Please enter your business or warehouse address.")
        self.assertContains(resp, "Please enter your business type")
        self.assertContains(resp, "Please confirm that you are authorised")

    def test_login_validation_and_inactive_account_handling(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("login"))

        # Empty fields
        empty_resp = client.post(
            reverse("login"),
            {"csrfmiddlewaretoken": extract_csrf(page), "email": "", "password": ""},
        )
        self.assertContains(empty_resp, "Please enter your email address.")
        self.assertContains(empty_resp, "Please enter your password.")

        # Inactive user with WRONG password -> generic error (no enumeration)
        wrong_pw_inactive = client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": extract_csrf(empty_resp),
                "email": self.inactive_user.email,
                "password": "WrongPassword123",
            },
        )
        self.assertContains(wrong_pw_inactive, "Invalid email or password.")
        self.assertNotContains(wrong_pw_inactive, "Your account is inactive.")

        # Inactive user with CORRECT password -> clear inactive notice
        right_pw_inactive = client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": extract_csrf(wrong_pw_inactive),
                "email": self.inactive_user.email,
                "password": "StrongPassword!123",
            },
        )
        self.assertContains(right_pw_inactive, "Your account is inactive.")

    def test_role_restricted_dashboards_and_navbar_states(self):
        guest = Client()
        # Unauthenticated dashboard access redirects to /login/
        self.assertRedirects(
            guest.get(reverse("seller-dashboard")),
            f"{reverse('login')}?next={reverse('seller-dashboard')}",
        )
        self.assertRedirects(
            guest.get(reverse("buyer-dashboard")),
            f"{reverse('login')}?next={reverse('buyer-dashboard')}",
        )

        # Guest homepage navbar
        guest_home = guest.get(reverse("home"))
        self.assertContains(guest_home, "Log in")
        self.assertContains(guest_home, "Sign up")
        self.assertNotContains(guest_home, "Admin Panel")
        self.assertNotContains(guest_home, "/admin/")

        # Seller login & cross-role denial
        seller_client = Client(enforce_csrf_checks=True)
        login_page = seller_client.get(reverse("login"))
        seller_client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": extract_csrf(login_page),
                "email": self.seller_user.email,
                "password": "StrongPassword!123",
            },
        )
        self.assertEqual(seller_client.get(reverse("seller-dashboard")).status_code, 200)
        self.assertEqual(seller_client.get(reverse("buyer-dashboard")).status_code, 403)
        seller_home = seller_client.get(reverse("home"))
        self.assertContains(seller_home, "Seller Dashboard")
        self.assertContains(seller_home, f"Hi, {self.seller_user.name}")
        self.assertNotContains(seller_home, "Admin Panel")
        self.assertNotContains(seller_home, "/admin/")

        # Buyer login & cross-role denial
        buyer_client = Client(enforce_csrf_checks=True)
        login_page2 = buyer_client.get(reverse("login"))
        buyer_client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": extract_csrf(login_page2),
                "email": self.buyer_user.email,
                "password": "StrongPassword!123",
            },
        )
        self.assertEqual(buyer_client.get(reverse("buyer-dashboard")).status_code, 200)
        self.assertEqual(buyer_client.get(reverse("seller-dashboard")).status_code, 403)
        buyer_home = buyer_client.get(reverse("home"))
        self.assertContains(buyer_home, "Buyer Dashboard")
        self.assertContains(buyer_home, f"Hi, {self.buyer_user.name}")
        self.assertNotContains(buyer_home, "Admin Panel")
        self.assertNotContains(buyer_home, "/admin/")

    def test_all_public_pages_render_without_admin_exposure(self):
        client = Client()
        for url_name in ("home", "about-us", "materials", "how-it-works", "faq", "contact"):
            resp = client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            self.assertNotContains(resp, "Admin Panel")
            self.assertNotContains(resp, "/admin/")
