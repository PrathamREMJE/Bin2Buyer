from django.urls import path

from . import views


urlpatterns = [
    path("buyer/catalogue/", views.buyer_catalogue, name="buyer-catalogue"),
    path("buyer/orders/", views.buyer_order_list, name="buyer-order-list"),
    path("buyer/orders/create/", views.buyer_order_create, name="buyer-order-create"),
    path("buyer/orders/<int:order_id>/", views.buyer_order_detail, name="buyer-order-detail"),
    path("buyer/orders/<int:order_id>/invoice/", views.buyer_order_invoice, name="buyer-order-invoice"),
    path("buyer/orders/<int:order_id>/payment/", views.buyer_order_payment, name="buyer-order-payment"),
    path("admin/buyer-payments/", views.admin_buyer_payment_queue, name="admin-buyer-payment-queue"),
    path("admin/buyer-payments/<int:payment_id>/verify/", views.admin_verify_buyer_payment, name="admin-verify-buyer-payment"),
    path("admin/buyer-deliveries/", views.admin_delivery_queue, name="admin-delivery-queue"),
    path("admin/buyer-deliveries/<int:order_id>/assign/", views.admin_assign_driver, name="admin-assign-driver"),
    path("admin/buyer-deliveries/rejected/", views.admin_buyer_rejected_delivery_queue, name="admin-buyer-rejected-delivery-queue"),
    path("admin/buyer-deliveries/rejected/<int:order_id>/resolve/", views.admin_resolve_buyer_rejected_delivery, name="admin-resolve-buyer-rejected-delivery"),
    path("driver/deliveries/", views.driver_delivery_list, name="driver-delivery-list"),
    path("driver/deliveries/<int:order_id>/", views.driver_delivery_detail, name="driver-delivery-detail"),
    path("buyer/deliveries/", views.buyer_delivery_list, name="buyer-delivery-list"),
    path("buyer/deliveries/<int:order_id>/", views.buyer_delivery_detail, name="buyer-delivery-detail"),
]
