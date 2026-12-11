
from django.contrib import admin
from django.urls import path
from . import views

from django.conf import settings
from django.conf.urls.static import static


urlpatterns = [
    path('admin/', admin.site.urls),

    # Public pages
    path('', views.home, name='home'),
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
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
