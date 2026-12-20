from django.urls import path

from . import views


urlpatterns = [
    path("buyer/managers/create/", views.buyer_manager_create, name="buyer-manager-create"),
]
