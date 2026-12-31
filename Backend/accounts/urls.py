from django.urls import path

from accounts import views


urlpatterns = [
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("seller/dashboard/", views.seller_dashboard_view, name="seller-dashboard"),
    path("seller/profile/", views.seller_profile_view, name="seller-profile"),
    path("seller/settings/", views.seller_settings_view, name="seller-settings"),
    path("buyer/dashboard/", views.buyer_dashboard_view, name="buyer-dashboard"),
]
