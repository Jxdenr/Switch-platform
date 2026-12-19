from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from core import auth_views as auth
from core import platform_views as plat
from core import team_views as team
from core import views as core
from core import terms
from core import activity_views
from captures import views as cap
from routetests import views as rtest
from crm import views as crm
from crm import billing_views as billing
from emails import views as emails
from imports import views as imp
from inventory import views as inv
from monitor import views as mon
from reconcile import views as rec
from sms import views as sms
from voice import views as voice
from voice import ivr_views as voice_ivr
from inventory import ratecard_views
from wholesale import api as wapi
from wholesale import views as ws
from wholesale import sender_views as sender

# Django admin's own login would skip lockout and two-factor: use ours.
admin.site.login = lambda request, extra_context=None: auth.login_view(request)

urlpatterns = [
    path("", core.dashboard, name="dashboard"),
    path("ui/", core.set_ui, name="set_ui"),
    path("health/", core.health, name="health"),
    path("health/status/", mon.health_status, name="health_status"),
    path("health/deploy/", mon.health_deploy, name="health_deploy"),
    path("help.js", core.help_js, name="help_js"),
    path("codes/", core.status_codes, name="status_codes"),
    path("terms/", terms.terms, name="terms"),
    path("search/", core.search, name="search"),
    path("", include("assistant.urls")),
    path("", include("connector.urls")),
    path("", include("womble.urls")),
    # Sign in and security
    path("login/", auth.login_view, name="login"),
    path("login/code/", auth.login_code, name="login_code"),
    path("logout/", auth.logout_view, name="logout"),
    path("password/forgot/", auth.password_reset, name="password_reset"),
    path("password/set/<uidb64>/<token>/", auth.set_password, name="set_password"),
    path("account/security/", auth.security_page, name="security"),
    # Logins and portals
    path("team/", team.team, name="team"),
    path("team/new/", team.team_edit, name="team_new"),
    path("team/<int:pk>/", team.team_edit, name="team_edit"),
    path("team/<int:pk>/action/", team.team_action, name="team_action"),
    path("settings/", team.portal_settings, name="portal_settings"),
    path("settings/activity/", activity_views.activity, name="activity"),
    path("settings/cleared-months.csv", team.cleared_totals, name="cleared_totals"),
    path("platform/email/", emails.email_page, name="platform_email"),
    path("settings/alerts/", mon.alert_settings, name="alert_settings"),
    path("attention/loss-intentional/", mon.loss_intentional, name="loss_intentional"),
    path("attention/loss-intentional/<int:pk>/undo/", mon.loss_flag_again, name="loss_flag_again"),
    path("import/", imp.start, name="import_start"),
    path("import/guide/", imp.guide, name="import_guide"),
    path("import/template.xlsx", imp.template_xlsx, name="import_template"),
    path("import/template/<slug:kind>.csv", imp.template_csv, name="import_template_csv"),
    path("import/<int:pk>/", imp.check, name="import_check"),
    path("import/<int:pk>/delete/", imp.delete, name="import_delete"),
    path("platform/", plat.overview, name="platform"),
    path("platform/portals/", team.platform, name="platform_portals"),
    path("platform/binds/", plat.binds, name="platform_binds"),
    path("platform/errors/", plat.errors, name="platform_errors"),
    path("platform/runbook/", plat.runbook, name="platform_runbook"),
    path("platform/lists/", plat.lists, name="platform_lists"),
    path("platform/alerts/", mon.platform_alerts, name="platform_alerts"),
    path("platform/<int:pk>/activity/", plat.portal_activity, name="platform_activity"),
    path("platform/<int:pk>/", team.platform_portal, name="platform_portal"),
    path("platform/<int:pk>/owners/<int:profile_pk>/", team.platform_owner_action, name="platform_owner_action"),
    # CRM
    path("accounts/", crm.account_list, name="account_list"),
    path("suppliers/", crm.account_list, {"kind": "supplier"}, name="supplier_list"),
    path("clients/", crm.account_list, {"kind": "client"}, name="client_list"),
    path("suppliers/traffic/", sms.supplier_traffic, name="supplier_traffic"),
    path("accounts/<int:pk>/documents/<slug:kind>/<str:period>/", crm.document_view, name="document"),
    path("accounts/<int:pk>/documents/send/", crm.document_send, name="document_send"),
    path("accounts/new/", crm.account_edit, name="account_new"),
    path("accounts/<int:pk>/", crm.account_detail, name="account_detail"),
    path("accounts/<int:pk>/edit/", crm.account_edit, name="account_edit"),
    path("accounts/<int:pk>/rate-card/", ratecard_views.rate_card, name="rate_card"),
    path("accounts/<int:pk>/rate-card/blank.xlsx", ratecard_views.rate_card_blank, name="rate_card_blank"),
    path("accounts/<int:pk>/rate-card/<int:card_pk>.<str:fmt>", ratecard_views.rate_card_download,
         name="rate_card_download"),
    path("accounts/<int:pk>/<slug:kind>/new/", crm.panel_edit, name="panel_new"),
    path("accounts/<int:pk>/<slug:kind>/<int:item>/", crm.panel_edit, name="panel_edit"),
    path("accounts/<int:pk>/<slug:kind>/<int:item>/view/", crm.panel_view, name="panel_view"),
    path("accounts/<int:pk>/<slug:kind>/<int:item>/delete/", crm.panel_delete, name="panel_delete"),
    path("binds/", crm.bind_status, name="bind_status"),
    path("captures/", cap.capture_list, name="capture_list"),
    path("tests/", rtest.test_list, name="route_test_list"),
    path("tests/start/", rtest.start_pick, name="route_test_start"),
    path("tests/new/<slug:kind>/<int:pk>/", rtest.new, name="route_test_new"),
    path("tests/<int:pk>/", rtest.detail, name="route_test_detail"),
    path("captures/new/<slug:kind>/<int:pk>/", cap.new, name="capture_new"),
    path("captures/<int:pk>/", cap.detail, name="capture_detail"),
    path("captures/<int:pk>/download/", cap.download, name="capture_download"),
    path("captures/<int:pk>/delete/", cap.delete, name="capture_delete"),
    path("statements/", crm.client_statements, name="client_statements"),
    path("billing/documents/", billing.documents, name="documents"),
    path("billing/checks/", rec.start, name="reconcile_start"),
    path("billing/checks/<int:pk>/", rec.check, name="reconcile_check"),
    path("billing/checks/<int:pk>/only-one-side.csv", rec.unmatched, name="reconcile_unmatched"),
    path("billing/checks/<int:pk>/delete/", rec.delete, name="reconcile_delete"),
    # Numbers
    path("billing-groups/", inv.group_list, name="group_list"),
    path("billing-groups/new/", inv.group_edit, name="group_new"),
    path("billing-groups/<int:pk>/", inv.group_detail, name="group_detail"),
    path("billing-groups/<int:pk>/edit/", inv.group_edit, name="group_edit"),
    path("numbers/", inv.number_list, name="number_list"),
    path("numbers/add/", inv.add_numbers, name="add_numbers"),
    path("numbers/bulk/", inv.bulk_action, name="number_bulk"),
    path("numbers/allocate/", inv.allocate_quantity, name="allocate_quantity"),
    # SMS
    path("sms/records/", sms.records, name="sms_records"),
    path("sms/ticker/", sms.ticker, name="sms_ticker"),
    path("sms/stats/", sms.stats, name="sms_stats"),
    path("sms/blocking/", sms.block_rules, name="block_rules"),
    path("sms/<int:pk>/resend/", sms.resend, name="sms_resend"),
    path("ingest/jasmin/", sms.ingest_jasmin, name="ingest_jasmin"),
    path("api/sms/inbound/", sms.api_inbound, name="api_inbound"),
    # Wholesale
    path("api/wholesale/send/", wapi.send, name="wholesale_send"),
    path("my/sent/", sender.sent, name="my_sent"),
    path("my/replies/", sender.replies, name="my_replies"),
    path("my/setup/", sender.setup, name="my_setup"),
    path("wholesale/", ws.overview, name="ws_overview"),
    path("wholesale/messages/", ws.message_list, name="ws_messages"),
    path("wholesale/replies/", ws.reply_list, name="ws_replies"),
    path("wholesale/quality/", ws.quality, name="ws_quality"),
    path("wholesale/profit/", ws.profit, name="ws_profit"),
    path("wholesale/routes/", ws.routes, name="ws_routes"),
    path("wholesale/networks/", ws.networks, name="ws_networks"),
    path("wholesale/accounts/<int:pk>/", ws.account, name="ws_account"),
    path("wholesale/smpp/<int:pk>/", ws.smpp_settings, name="ws_smpp"),
    # Voice
    path("voice/cdrs/", voice.cdrs, name="cdrs"),
    path("voice/stats/", voice.stats, name="voice_stats"),
    path("voice/margins/", voice.margins, name="voice_margins"),
    path("voice/menus/", voice_ivr.menu_list, name="ivr_list"),
    path("voice/menus/new/", voice_ivr.menu_edit, name="ivr_new"),
    path("voice/menus/<int:pk>/", voice_ivr.menu_edit, name="ivr_edit"),
    path("voice/menus/<int:pk>/audio/<str:which>/", voice_ivr.menu_audio, name="ivr_audio"),
    path("voice/voicemail/", voice_ivr.voicemail_list, name="voicemail"),
    path("voice/voicemail/<int:pk>.wav", voice_ivr.voicemail_audio, name="voicemail_audio"),
    path("ingest/freeswitch/", voice.ingest_freeswitch, name="ingest_freeswitch"),
    path("api/voice/route/", voice.route_call, name="voice_route"),
    path("api/voice/hangup/", voice.call_ended, name="voice_hangup"),
    path("api/voice/dialplan/", voice.freeswitch_dialplan, name="voice_dialplan"),
] + ([path("admin/", admin.site.urls)] if settings.DJANGO_ADMIN_ENABLED else [])
