from django.urls import path

from . import views


urlpatterns = [
    path("seller/pickups/", views.seller_pickup_list, name="seller_pickup_list"),
    path("seller/pickups/create/", views.seller_pickup_create, name="seller_pickup_create"),
    path("seller/pickups/<int:request_id>/", views.seller_pickup_detail, name="seller_pickup_detail"),
]
