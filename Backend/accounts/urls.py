from django.urls import path

from accounts import views


urlpatterns = [
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("seller/dashboard/", views.seller_dashboard_view, name="seller-dashboard"),
    path("buyer/dashboard/", views.buyer_dashboard_view, name="buyer-dashboard"),
]
