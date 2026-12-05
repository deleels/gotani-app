from django.contrib.auth.decorators import login_required
from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("staf/", views.StaffView.as_view(), name="staff"),
    path("staf/<int:pk>/<str:action>/", views.StaffActionView.as_view(), name="staff_action"),
    path("akun/profil/", views.ProfileView.as_view(), name="profile"),
    path("akun/bahasa/", views.SetLanguageView.as_view(), name="set_language"),
    path("notifikasi/", views.NotificationsView.as_view(), name="notifications"),
    path("pengaturan/", views.SettingsView.as_view(), name="settings"),
    path("pengaturan/satelit/", views.AgroKeyView.as_view(), name="settings_agro_key"),
    path("kebun/pilih/", views.FarmPickView.as_view(), name="farm_pick"),
    path("kebun/baru/", views.FarmCreateView.as_view(), name="farm_create"),
    path("kebun/<int:pk>/<str:action>/", views.FarmLifecycleView.as_view(), name="farm_lifecycle"),
    path("pengaturan/tera/", views.ScaleCertificateView.as_view(), name="scales"),
    path("log-aktivitas/", views.AuditLogView.as_view(), name="audit_log"),
    path("akun/kata-sandi/", login_required(views.PasswordChangeView.as_view()), name="password_change"),
]
