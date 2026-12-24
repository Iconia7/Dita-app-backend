from django.urls import path

from . import views

urlpatterns = [
    path("site/", views.SiteView.as_view(), name="site"),
    path("contact/", views.ContactView.as_view(), name="contact"),
]
