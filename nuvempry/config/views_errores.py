from django.contrib import messages
from django.http import HttpResponseForbidden, HttpResponseNotFound
from django.shortcuts import redirect


def _es_navegacion(request):
    """True si es el navegador cargando una página (no fetch/AJAX)."""
    modo = request.headers.get("Sec-Fetch-Mode")
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return False
    # None = cliente sin el header (curl, tests, navegador antiguo)
    return modo in (None, "navigate")  


def _destino(request):
    return "home" if request.user.is_authenticated else "login"


def error_403(request, exception=None):
    if not _es_navegacion(request):
        return HttpResponseForbidden("No tienes permiso.")
    if request.user.is_authenticated:
        messages.warning(request, "No tienes permiso para acceder a esa página.")
    return redirect(_destino(request))


def error_404(request, exception=None):
    if not _es_navegacion(request):
        return HttpResponseNotFound("No encontrado.")
    return redirect(_destino(request))