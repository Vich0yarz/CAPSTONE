from django.urls import include, path

urlpatterns = [
    path("", include("accounts.urls")),
    path("", include("inventory.urls")),
    path("", include("audit.urls")),
]

handler403 = "config.views_errores.error_403"
handler404 = "config.views_errores.error_404"