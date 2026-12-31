from django.urls import path

from . import views


urlpatterns = [
    path("driver/dashboard/", views.driver_dashboard, name="driver-dashboard"),
    path("driver/pickups/available/", views.driver_available_pickups, name="driver-pickup-available-list"),
    path("driver/pickups/available/<int:request_id>/", views.driver_available_pickup_detail, name="driver-pickup-available-detail"),
    path("driver/pickups/<int:request_id>/accept/", views.driver_accept_pickup, name="driver-pickup-accept"),
    path("driver/pickups/assigned/", views.driver_assigned_pickups, name="driver-pickup-assigned-list"),
    path("driver/pickups/<int:request_id>/", views.driver_assigned_pickup_detail, name="driver-pickup-assigned-detail"),
    path("driver/pickups/<int:request_id>/start/", views.driver_start_pickup, name="driver-pickup-start"),
    path("driver/pickups/<int:request_id>/inspect/", views.driver_inspection, name="driver-pickup-inspect"),
    path("driver/pickups/<int:request_id>/confirm-collection/", views.driver_confirm_collection, name="driver-pickup-confirm-collection"),
    path("driver/pickups/<int:request_id>/record-payment/", views.driver_record_seller_payment, name="driver-pickup-record-payment"),
    path("seller/pickups/", views.seller_pickup_list, name="seller_pickup_list"),
    path("seller/payments/", views.seller_payment_history, name="seller-payment-history"),
    path("seller/payments/<int:payment_id>/receipt/", views.seller_payment_receipt, name="seller-payment-receipt"),
    path("seller/payments/<int:payment_id>/confirm/", views.seller_confirm_payment_received, name="seller-payment-confirm-received"),
    path("seller/payments/<int:payment_id>/dispute/", views.seller_dispute_payment, name="seller-payment-dispute"),
    path("seller/pickups/create/", views.seller_pickup_create, name="seller_pickup_create"),
    path("seller/pickups/<int:request_id>/", views.seller_pickup_detail, name="seller_pickup_detail"),
    path("seller/pickups/<int:request_id>/photo/", views.seller_pickup_photo, name="seller_pickup_photo"),
    path("seller/pickups/<int:request_id>/offer/accept/", views.seller_offer_accept, name="seller_offer_accept"),
    path("seller/pickups/<int:request_id>/offer/decline/", views.seller_offer_decline, name="seller_offer_decline"),
]
