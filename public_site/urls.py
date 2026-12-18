from django.urls import path
from . import views

urlpatterns = [
    path('', views.home_page, name='home'),
    path('address-suggest/', views.address_suggest, name='address_suggest'),
]