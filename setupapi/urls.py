from django.urls import path

from . import api, views

urlpatterns = [
    path("api/v1/", api.index, name="setup_api"),
    path("api/v1/openapi.json", views.openapi_json, name="setup_api_openapi"),
    path("api/v1/format/", api.format_view, name="setup_api_format"),
    path("api/v1/setup/", api.setup, name="setup_api_setup"),
    path("api/v1/changes/", api.changes, name="setup_api_changes"),
    path("api/v1/changes/<int:pk>/", api.change_detail, name="setup_api_change"),
    path("api/v1/accounts/<int:pk>/", api.account_detail, name="setup_api_account"),
    path("api/v1/route-plans/<int:pk>/", api.plan_detail, name="setup_api_plan"),
    path("api/v1/connections/<slug:bind_type>/<int:pk>/", api.connection_detail, name="setup_api_connection"),
    path("api/v1/<slug:slug>/", api.resource, name="setup_api_resource"),
    path("api/docs/", views.docs, name="setup_api_docs"),
    path("api/docs/openapi.json", views.openapi_download, name="setup_api_openapi_download"),
    path("settings/api-keys/", views.keys, name="setup_api_keys"),
    path("settings/api-keys/<int:pk>/revoke/", views.revoke, name="setup_api_revoke"),
]
