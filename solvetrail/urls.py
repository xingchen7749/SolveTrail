from django.contrib.auth import views as auth
from django.urls import path

from training.views import accounts, admin_console, contest_center, discovery, records, registration

from training.views.appearance import appearance

urlpatterns = [
    path("settings/appearance/", appearance, name="appearance"),
    path("admin-console/domains/", admin_console.domains_page, name="domains"),
    path("admin-console/domains/status/", admin_console.domains_status, name="domains-status"),
    path("admin-console/domains/<str:action>/", admin_console.domain_action, name="domain-action"),
    path("site-health/", admin_console.site_health, name="site-health"),
    path("admin-console/site-updates/", admin_console.site_updates_page, name="site-updates"),
    path("admin-console/site-updates/status/", admin_console.site_update_status, name="site-update-status"),
    path("admin-console/site-updates/check/", admin_console.site_update_request, {"action": "check"}, name="site-update-check"),
    path("admin-console/site-updates/upgrade/", admin_console.site_update_request, {"action": "upgrade"}, name="site-update-apply"),
    path("admin-console/site-updates/settings/", admin_console.site_update_request, {"action": "settings"}, name="site-update-settings"),
    path("admin-console/", admin_console.console, name="admin-console"),
    path("admin-console/member-link/", admin_console.member_link, name="admin-member-link"),
    path("admin-console/users/", admin_console.user_list, name="admin-users"),
    path("admin-console/users/new/", admin_console.user_edit, name="admin-user-add"),
    path("admin-console/users/<int:pk>/", admin_console.user_edit, name="admin-user-edit"),
    path("admin-console/users/<int:pk>/password/", admin_console.user_password, name="admin-user-password"),
    path("admin-console/users/<int:pk>/delete/", admin_console.user_delete, name="admin-user-delete"),
    path("admin-console/groups/", admin_console.group_list, name="admin-groups"),
    path("admin-console/groups/new/", admin_console.group_edit, name="admin-group-add"),
    path("admin-console/groups/<int:pk>/", admin_console.group_edit, name="admin-group-edit"),
    path("admin-console/groups/<int:pk>/delete/", admin_console.group_delete, name="admin-group-delete"),
    path("login/", auth.LoginView.as_view(template_name="training/login.html"), name="login"),
    path("register/", registration.register, name="register"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("", records.dashboard, name="dashboard"),
    path("records/", records.records, name="records"),
    path("api/catalog/jobs/<int:pk>/", discovery.job_status, name="catalog-job-status"),
    path("contest-center/", contest_center.calendar, name="contest-center"),
    path("tracker/", contest_center.tracker, name="tracker"),
    path("contest-center/actions/", contest_center.action, name="contest-center-action"),
    path("api/contest-center/status/", contest_center.status, name="contest-center-status"),
    path("catalog/<int:pk>/", records.problem_detail, name="problem"),
    path("accounts/", accounts.accounts, name="accounts"),
    path("accounts/sync/", accounts.start_all_sync, name="start-all-sync"),
    path("accounts/<int:pk>/delete/", accounts.delete_account, name="delete-account"),
    path("accounts/<int:pk>/sync/", accounts.start_sync, name="start-sync"),
    path("accounts/<int:pk>/session/", accounts.account_session, name="account-session"),
    path("api/accounts/<int:pk>/sync/", accounts.sync_status, name="sync-status"),
]
