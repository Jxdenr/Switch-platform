from django.urls import path, re_path

from . import mcp, oauth, views

urlpatterns = [
    path("mcp", mcp.endpoint, name="mcp"),
    path("mcp/", mcp.endpoint, name="mcp_slash"),
    re_path(r"^\.well-known/oauth-protected-resource(?P<suffix>/.*)?$", oauth.protected_resource,
            name="oauth_protected_resource"),
    re_path(r"^\.well-known/oauth-authorization-server(?P<suffix>/.*)?$", oauth.authorization_server,
            name="oauth_authorization_server"),
    path("oauth/register", oauth.register, name="oauth_register"),
    path("oauth/authorize", oauth.authorize, name="oauth_authorize"),
    path("oauth/token", oauth.token, name="oauth_token"),
    path("oauth/revoke", oauth.revoke, name="oauth_revoke"),
    path("claude/", views.page, name="claude_connector"),
    path("claude/switch/", views.switch, name="claude_connector_switch"),
    path("claude/<int:pk>/disconnect/", views.disconnect, name="claude_disconnect"),
]
