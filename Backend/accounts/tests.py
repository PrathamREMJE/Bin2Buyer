import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.conf import settings
from django.test import Client, TestCase
from django.utils import timezone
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

    def test_independent_role_sessions_and_role_page_isolation(self):
        driver = User.objects.create_user(
            email="driver@bin2buyer.in", name="Driver", password="StrongPassword!123",
            phone="9876543213", role="DRIVER",
        )
        manager = User.objects.create_user(
            email="manager@bin2buyer.in", name="Buyer Manager", password="StrongPassword!123",
            phone="9876543214", role="BUYER_MANAGER", organization=self.buyer_org,
        )
        seller_client, driver_client, buyer_client, manager_client = (Client() for _ in range(4))
        for client, user in ((seller_client, self.seller_user), (driver_client, driver),
                             (buyer_client, self.buyer_user), (manager_client, manager)):
            client.force_login(user)

        self.assertEqual(seller_client.get(reverse("seller-dashboard")).status_code, 200)
        self.assertEqual(driver_client.get(reverse("driver-dashboard")).status_code, 200)
        self.assertEqual(buyer_client.get(reverse("buyer-dashboard")).status_code, 200)
        manager_dashboard = manager_client.get(reverse("buyer-dashboard"))
        self.assertEqual(manager_dashboard.status_code, 200)
        self.assertContains(manager_dashboard, 'class="buyer-secondary-btn" href="/buyer/catalogue/">Browse catalogue</a>')
        self.assertNotContains(buyer_client.get(reverse("buyer-dashboard")), "manager-portal-shell")
        self.assertContains(manager_client.get(reverse("buyer-dashboard")), "manager-portal-shell")
        self.assertNotContains(driver_client.get(reverse("driver-dashboard")), "manager-portal-shell")
        self.assertEqual(seller_client.get(reverse("driver-dashboard")).status_code, 403)
        self.assertEqual(seller_client.get(reverse("buyer-dashboard")).status_code, 403)
        self.assertEqual(driver_client.get(reverse("seller-dashboard")).status_code, 403)
        self.assertEqual(driver_client.get(reverse("buyer-dashboard")).status_code, 403)
        self.assertEqual(buyer_client.get(reverse("seller-dashboard")).status_code, 403)
        self.assertEqual(manager_client.get(reverse("buyer-manager-create")).status_code, 403)

        # Sessions are independent: each client retains its own principal and
        # logging out one client leaves the others authenticated.
        self.assertNotEqual(seller_client.cookies["b2b_public_sessionid"].value,
                            driver_client.cookies["b2b_public_sessionid"].value)
        self.assertEqual(seller_client.get(reverse("home")).wsgi_request.user, self.seller_user)
        self.assertEqual(driver_client.get(reverse("home")).wsgi_request.user, driver)
        self.assertEqual(buyer_client.get(reverse("home")).wsgi_request.user, self.buyer_user)
        seller_client.post(reverse("logout"))
        self.assertFalse(seller_client.get(reverse("home")).wsgi_request.user.is_authenticated)
        self.assertTrue(driver_client.get(reverse("home")).wsgi_request.user.is_authenticated)
        self.assertTrue(buyer_client.get(reverse("home")).wsgi_request.user.is_authenticated)

    def test_admin_and_public_sessions_are_independent_clients(self):
        admin_client, seller_client = Client(), Client()
        admin_client.force_login(self.admin_user)
        # force_login writes the default cookie; place its session key under
        # the admin cookie name to model the isolated admin login workflow.
        admin_client.cookies[settings.ADMIN_SESSION_COOKIE_NAME] = admin_client.cookies[settings.SESSION_COOKIE_NAME].value
        del admin_client.cookies[settings.SESSION_COOKIE_NAME]
        seller_client.force_login(self.seller_user)
        self.assertEqual(admin_client.get("/admin/").wsgi_request.user, self.admin_user)
        self.assertFalse(admin_client.get(reverse("home")).wsgi_request.user.is_authenticated)
        self.assertEqual(seller_client.get(reverse("home")).wsgi_request.user, self.seller_user)
        self.assertEqual(seller_client.get("/admin/").status_code, 302)

    def test_login_rotates_session_key_and_logout_clears_current_session(self):
        client = Client()
        page = client.get(reverse("login"))
        old_key = client.cookies["b2b_public_sessionid"].value
        response = client.post(reverse("login"), {
            "email": self.seller_user.email, "password": "StrongPassword!123",
        })
        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(client.cookies["b2b_public_sessionid"].value, old_key)
        client.post(reverse("logout"))
        self.assertFalse(client.get(reverse("home")).wsgi_request.user.is_authenticated)

    def test_sliding_timeout_and_expired_session(self):
        client = Client()
        client.force_login(self.seller_user)
        session = client.session
        self.assertEqual(session.get_expiry_age(), 7200)
        session.set_expiry(30)
        session.save()
        client.cookies["b2b_public_sessionid"] = session.session_key
        client.get(reverse("home"))
        self.assertEqual(client.session.get_expiry_age(), 7200)

        expired = client.session
        expired.set_expiry(timezone.now() - timedelta(seconds=1))
        expired.save()
        client.cookies["b2b_public_sessionid"] = expired.session_key
        response = client.get(reverse("seller-dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(response.wsgi_request.user.is_authenticated)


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


class SellerAccountPortalTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email="seller-portal@example.com",
            name="Seller Portal",
            password="StrongPassword!123",
            phone="9876543210",
            role="SELLER",
            address="12 Market Road",
        )
        self.client.force_login(self.seller)

    def test_profile_displays_registered_account_information_and_shared_navigation(self):
        response = self.client.get(reverse("seller-profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.seller.email)
        self.assertContains(response, "Active")
        self.assertContains(response, "12 Market Road")
        for route_name in (
            "seller-dashboard",
            "seller_pickup_list",
            "seller_pickup_create",
            "notification-list",
            "seller-payment-history",
            "seller-profile",
            "seller-settings",
            "seller-support",
        ):
            self.assertContains(response, reverse(route_name))

    def test_profile_update_cannot_change_protected_account_fields(self):
        response = self.client.post(
            reverse("seller-profile"),
            {
                "name": "  Asha   Seller ",
                "phone": "9876543211",
                "address": "  99 New Road  ",
                "email": "attacker@example.com",
                "role": "ADMIN",
                "status": "ACTIVE",
                "is_staff": "on",
                "is_superuser": "on",
            },
        )
        self.assertRedirects(response, reverse("seller-profile"))
        self.seller.refresh_from_db()
        self.assertEqual(self.seller.name, "Asha Seller")
        self.assertEqual(self.seller.phone, "9876543211")
        self.assertEqual(self.seller.address, "99 New Road")
        self.assertEqual(self.seller.email, "seller-portal@example.com")
        self.assertEqual(self.seller.role, "SELLER")
        self.assertFalse(self.seller.is_staff)
        self.assertFalse(self.seller.is_superuser)

    def test_profile_rejects_invalid_phone_without_saving_changes(self):
        response = self.client.post(
            reverse("seller-profile"),
            {"name": "Changed Name", "phone": "123", "address": "New address"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "valid 10-digit mobile number")
        self.seller.refresh_from_db()
        self.assertEqual(self.seller.name, "Seller Portal")
        self.assertEqual(self.seller.phone, "9876543210")

    def test_password_change_uses_django_validation_and_keeps_session_authenticated(self):
        response = self.client.post(
            reverse("seller-settings"),
            {
                "old_password": "StrongPassword!123",
                "new_password1": "AnotherStrongPassword!456",
                "new_password2": "AnotherStrongPassword!456",
            },
        )
        self.assertRedirects(response, reverse("seller-settings"))
        self.seller.refresh_from_db()
        self.assertTrue(self.seller.check_password("AnotherStrongPassword!456"))
        self.assertEqual(self.client.get(reverse("seller-profile")).status_code, 200)

    def test_anonymous_and_non_seller_users_cannot_access_seller_account_routes(self):
        self.client.logout()
        for route_name in ("seller-profile", "seller-settings"):
            response = self.client.get(reverse(route_name))
            self.assertEqual(response.status_code, 302)
            self.assertIn(reverse("login"), response["Location"])

        buyer = User.objects.create_user(
            email="seller-portal-buyer@example.com",
            name="Buyer",
            password="StrongPassword!123",
            phone="9876543212",
            role="BUYER_ADMIN",
        )
        self.client.force_login(buyer)
        for route_name in ("seller-profile", "seller-settings"):
            self.assertEqual(self.client.get(reverse(route_name)).status_code, 403)

    def test_driver_and_buyer_navigation_remains_role_specific(self):
        driver = User.objects.create_user(
            email="seller-portal-driver@example.com",
            name="Driver",
            password="StrongPassword!123",
            phone="9876543213",
            role="DRIVER",
        )
        self.client.force_login(driver)
        driver_response = self.client.get(reverse("driver-dashboard"))
        self.assertEqual(driver_response.status_code, 200)
        self.assertEqual(driver_response.context["completed_count"], 0)
        self.assertContains(driver_response, reverse("driver-pickup-available-list"))
        self.assertContains(driver_response, reverse("driver-pickup-assigned-list"))
        self.assertNotContains(driver_response, reverse("seller-payment-history"))

        organization = BuyerOrganization.objects.create(
            company_name="Seller Portal Buyer Organization",
            company_email="seller-portal-organization@example.com",
            company_phone="9876543214",
            company_address="12 Buyer Road",
            business_type="Recycler",
        )
        buyer = User.objects.create_user(
            email="seller-portal-buyer@example.com",
            name="Buyer",
            password="StrongPassword!123",
            phone="9876543215",
            role="BUYER_ADMIN",
            organization=organization,
        )
        self.client.force_login(buyer)
        buyer_response = self.client.get(reverse("buyer-dashboard"))
        self.assertEqual(buyer_response.status_code, 200)
        self.assertContains(buyer_response, reverse("buyer-catalogue"))
        self.assertContains(buyer_response, reverse("buyer-order-list"))
        self.assertNotContains(buyer_response, "Available catalogue lines")
        self.assertNotContains(buyer_response, "Eligible quantity")
        self.assertNotIn("available_inventory_count", buyer_response.context)
        self.assertNotIn("available_inventory_quantity", buyer_response.context)
        self.assertEqual(buyer_response.context["active_orders_count"], 0)
        self.assertEqual(buyer_response.context["pending_approvals_count"], 0)
        self.assertEqual(buyer_response.context["upcoming_deliveries_count"], 0)
        self.assertEqual(buyer_response.context["deliveries_awaiting_confirmation_count"], 0)
        self.assertEqual(buyer_response.context["active_managers_count"], 0)
        self.assertNotContains(buyer_response, reverse("seller-profile"))

    def test_staff_driver_cannot_access_driver_delivery_views(self):
        staff_driver = User.objects.create_user(
            email="staff-driver@example.com",
            name="Staff Driver",
            phone="9876543216",
            role="DRIVER",
            is_staff=True,
        )
        self.client.force_login(staff_driver)

        for route_name, kwargs in (
            ("driver-dashboard", {}),
            ("driver-delivery-list", {}),
            ("driver-delivery-detail", {"order_id": 1}),
        ):
            with self.subTest(route=route_name):
                self.assertEqual(
                    self.client.get(reverse(route_name, kwargs=kwargs)).status_code,
                    403,
                )
