from django.urls import path

from . import views


urlpatterns = [
    path("buyer/managers/create/", views.buyer_manager_create, name="buyer-manager-create"),
    path("buyer/managers/<int:manager_id>/remove/", views.buyer_manager_remove, name="buyer-manager-remove"),
]
