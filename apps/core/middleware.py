"""Middleware del núcleo: usuario para la auditoría en PostgreSQL y cambio de clave obligatorio."""

from django.conf import settings
from django.db import connection
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse


class UsuarioAuditoriaMiddleware:
    """
    Informa a PostgreSQL qué usuario hace cada petición, para que los triggers de
    auditoría (core_registrocambio) y el historial de formularios registren al autor.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        usuario = getattr(request, "user", None)
        uid = str(usuario.pk) if usuario is not None and usuario.is_authenticated else ""
        self._fijar(uid)
        try:
            return self.get_response(request)
        finally:
            self._fijar("")

    @staticmethod
    def _fijar(valor: str) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('callflow.usuario_id', %s, false)", [valor])


class CambioClaveObligatorioMiddleware:
    """Mientras la contraseña sea temporal, el usuario solo puede cambiarla o cerrar sesión."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        usuario = getattr(request, "user", None)
        if usuario is not None and usuario.is_authenticated and usuario.debe_cambiar_clave:
            permitidas = {reverse("cambiar_clave"), reverse("logout")}
            if request.path not in permitidas and not request.path.startswith("/" + settings.STATIC_URL.lstrip("/")):
                return redirect("cambiar_clave")
        return self.get_response(request)


class RechazarCaracterNuloMiddleware:
    """
    PostgreSQL no admite el carácter NUL (\\x00) en un texto: un filtro con «%00» en la dirección terminaba en
    error 500 (ValueError de psycopg2). Ningún dato legítimo lo trae, así que se responde 400 antes de la vista.
    Los formularios multipart (archivos) no se revisan aquí: sus campos de texto los validan los formularios de Django.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        datos = [request.GET]
        if request.method == "POST" and request.content_type == "application/x-www-form-urlencoded":
            datos.append(request.POST)
        for consulta in datos:
            for clave, valores in consulta.lists():
                if "\x00" in clave or any("\x00" in v for v in valores):
                    return HttpResponseBadRequest("La petición tiene caracteres no válidos.")
        return self.get_response(request)
