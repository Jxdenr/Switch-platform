from django.urls import path

from . import views

urlpatterns = [
    path("numbers/allocations/", views.overview, name="womble"),
    path("numbers/allocations/insights/", views.insights, name="womble_insights"),
    path("numbers/allocations/new/", views.build, name="womble_new"),
    path("numbers/allocations/<int:pk>/", views.run_detail, name="womble_run"),
    path("numbers/allocations/<int:pk>/action/", views.run_action, name="womble_run_action"),
    path("numbers/allocations/<int:pk>/file.xlsx", views.run_file, name="womble_run_file"),
    path("numbers/allocations/clients/<int:pk>/remove/", views.client_remove, name="womble_client_remove"),
]
