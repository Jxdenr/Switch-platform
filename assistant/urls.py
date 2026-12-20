from django.urls import path

from . import views

urlpatterns = [
    path("help/", views.home, name="assistant"),
    path("help/send/", views.send, name="assistant_send"),
    path("help/inbox/", views.inbox, name="assistant_inbox"),
    path("help/<int:pk>/live/", views.live, name="assistant_live"),
    path("help/imports/<int:pk>/", views.import_draft, name="assistant_import"),
    path("help/<int:pk>/messages/<int:message_id>/rate/", views.rate_message, name="assistant_rate_message"),
    path("help/<int:pk>/rate/", views.rate, name="assistant_rate"),
    path("help/<int:pk>/escalate/", views.escalate, name="assistant_escalate"),
    path("help/chats/<int:pk>/", views.chat_detail, name="assistant_chat"),
    path("help/changes/<int:pk>/", views.change_detail, name="assistant_change"),
    path("account/telegram/", views.telegram_page, name="telegram"),
]
