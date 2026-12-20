from django.urls import path

from . import views


urlpatterns = [
    path("buyer/catalogue/", views.buyer_catalogue, name="buyer-catalogue"),
    path("buyer/orders/", views.buyer_order_list, name="buyer-order-list"),
    path("buyer/orders/create/", views.buyer_order_create, name="buyer-order-create"),
    path("buyer/orders/<int:order_id>/", views.buyer_order_detail, name="buyer-order-detail"),
]
