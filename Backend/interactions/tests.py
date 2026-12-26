from datetime import date

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from materials.models import Material
from waste_collection.models import PickupRequest

from .models import Complaint, Feedback


User = get_user_model()


class SellerSupportPortalTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email="support-seller@example.com",
            name="Support Seller",
            password="StrongPassword!123",
            phone="9876543201",
            role="SELLER",
        )
        self.other_seller = User.objects.create_user(
            email="support-other@example.com",
            name="Other Seller",
            password="StrongPassword!123",
            phone="9876543202",
            role="SELLER",
        )
        self.driver = User.objects.create_user(
            email="support-driver@example.com",
            name="Support Driver",
            password="StrongPassword!123",
            phone="9876543203",
            role="DRIVER",
        )
        self.material = Material.objects.create(material_name="Support Paper")
        self.own_pickup = self.make_pickup(self.seller, "COMPLETED")
        self.other_pickup = self.make_pickup(self.other_seller, "COMPLETED")
        self.client.force_login(self.seller)

    def make_pickup(self, seller, status):
        return PickupRequest.objects.create(
            seller=seller,
            material=self.material,
            estimated_weight="5.000",
            waste_photo="pickup_photos/support.jpg",
            pickup_address="Private address",
            preferred_date=date.today(),
            assigned_driver=self.driver,
            request_status=status,
        )

    def test_seller_can_submit_and_view_owned_complaint(self):
        response = self.client.post(
            reverse("seller-support-submit"),
            {
                "submission_type": "complaint",
                "complaint-subject": "Collection delay",
                "complaint-description": "Please review the scheduled pickup.",
                "complaint-pickup_request": str(self.own_pickup.pk),
                "complaint-user": str(self.other_seller.pk),
                "complaint-status": "RESOLVED",
                "complaint-admin_remarks": "Forged internal data",
            },
        )
        self.assertRedirects(response, reverse("seller-support"))
        complaint = Complaint.objects.get()
        self.assertEqual(complaint.user, self.seller)
        self.assertEqual(complaint.pickup_request, self.own_pickup)
        self.assertEqual(complaint.status, "OPEN")
        self.assertEqual(complaint.admin_remarks, "")
        self.assertContains(self.client.get(reverse("seller-support")), "Collection delay")

    def test_complaint_cannot_be_linked_to_another_sellers_pickup(self):
        response = self.client.post(
            reverse("seller-support-submit"),
            {
                "submission_type": "complaint",
                "complaint-subject": "Foreign pickup",
                "complaint-description": "Attempt to attach foreign request.",
                "complaint-pickup_request": str(self.other_pickup.pk),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Complaint.objects.exists())

    def test_feedback_is_scoped_to_own_completed_pickup_and_assigned_driver(self):
        response = self.client.post(
            reverse("seller-support-submit"),
            {
                "submission_type": "feedback",
                "feedback-pickup_request": str(self.own_pickup.pk),
                "feedback-rating": "5",
                "feedback-comment": "  Smooth collection.  ",
                "feedback-user": str(self.other_seller.pk),
                "feedback-driver": str(self.other_seller.pk),
            },
        )
        self.assertRedirects(response, reverse("seller-support"))
        feedback = Feedback.objects.get()
        self.assertEqual(feedback.user, self.seller)
        self.assertEqual(feedback.driver, self.driver)
        self.assertEqual(feedback.pickup_request, self.own_pickup)
        self.assertEqual(feedback.rating, 5)
        self.assertEqual(feedback.comment, "Smooth collection.")

        invalid_response = self.client.post(
            reverse("seller-support-submit"),
            {
                "submission_type": "feedback",
                "feedback-pickup_request": str(self.other_pickup.pk),
                "feedback-rating": "4",
                "feedback-comment": "",
            },
        )
        self.assertEqual(invalid_response.status_code, 200)
        self.assertEqual(Feedback.objects.count(), 1)

    def test_support_history_only_shows_current_sellers_records(self):
        Complaint.objects.create(
            user=self.seller,
            subject="My complaint",
            description="My details",
        )
        Complaint.objects.create(
            user=self.other_seller,
            subject="Other private complaint",
            description="Private details",
        )
        response = self.client.get(reverse("seller-support"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My complaint")
        self.assertContains(response, "My details")
        self.assertNotContains(response, "Other private complaint")
        self.assertNotContains(response, "Private details")

    def test_support_routes_require_an_active_seller(self):
        self.client.logout()
        for route_name in ("seller-support", "seller-support-submit"):
            method = self.client.post if route_name.endswith("submit") else self.client.get
            response = method(reverse(route_name))
            self.assertEqual(response.status_code, 302)

        buyer = User.objects.create_user(
            email="support-buyer@example.com",
            name="Buyer",
            password="StrongPassword!123",
            phone="9876543204",
            role="BUYER_ADMIN",
        )
        self.client.force_login(buyer)
        self.assertEqual(self.client.get(reverse("seller-support")).status_code, 403)

    def test_complaint_submission_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.seller)
        response = client.post(
            reverse("seller-support-submit"),
            {
                "submission_type": "complaint",
                "complaint-subject": "Missing token",
                "complaint-description": "This request should be rejected.",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Complaint.objects.exists())
