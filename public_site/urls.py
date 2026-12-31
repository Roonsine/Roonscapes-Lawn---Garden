from django.contrib.sitemaps.views import sitemap
from django.urls import path

from . import views
from .sitemaps import StaticViewSitemap

urlpatterns = [
    path('', views.home_page, name='home'),
    path('address-suggest/', views.address_suggest, name='address_suggest'),
    path('robots.txt', views.robots_txt, name='robots_txt'),
    path('sitemap.xml', sitemap, {'sitemaps': {'pages': StaticViewSitemap}}, name='sitemap'),
]