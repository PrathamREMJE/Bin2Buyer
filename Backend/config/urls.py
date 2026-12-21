
from django.contrib import admin
from django.urls import path, include
from . import views

from django.conf import settings
from django.conf.urls.static import static


urlpatterns = [
    # Let the delivery assignment endpoints under /admin/ resolve before the
    # Django admin catch-all while preserving the existing admin routes.
    path('', include("orders.urls")),
    path('', include("interactions.urls")),
    path('admin/', admin.site.urls),

    # Public pages
    path('', views.home, name='home'),
    path('', include("accounts.urls")),
    path('', include("waste_collection.urls")),
    path('', include("organizations.urls")),
    path('about-us/',views.about_us_view,name='about-us'),
    path('materials/',views.materials_view,name='materials'),
    path('how-it-works/',views.how_it_works_view,name='how-it-works'),
    path('faq/',views.faq_view,name='faq'),
    path('contact/',views.contact_view,name='contact'),

]


if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )
