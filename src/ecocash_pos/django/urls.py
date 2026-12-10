from django.urls import path

from . import views

app_name = "ecocash_pos"

urlpatterns = [
    path("<uuid:merchant_id>/callback/", views.callback, name="callback"),
]
