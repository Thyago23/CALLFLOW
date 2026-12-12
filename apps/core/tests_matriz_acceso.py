"""
Recorre TODAS las rutas del sistema (auditoría de diciembre de 2026):

- sin sesión, ninguna pantalla se abre (solo el ingreso y el service worker);
- con cada rol, ninguna ruta termina en error 500, ni por GET ni por POST vacío;
- los filtros editados a mano en la dirección (fechas imposibles como 2026-02-31, «%00», ids absurdos)
  responden con la pantalla o con 400, nunca con 500.

Si se agrega una ruta nueva, queda cubierta sola. Con MATRIZ_ACCESO_SALIDA=<archivo.json> se vuelca la
matriz completa de códigos por rol, útil para revisar a mano quién entra a qué.
"""
import json
import os
import re

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver

from apps.core.models import Rol, Usuario

PUBLICAS = {"login", "service_worker"}


def _rutas(resolver=None, prefijo="", ns=""):
    resolver = resolver or get_resolver()
    for p in resolver.url_patterns:
        if isinstance(p, URLResolver):
            nuevo_ns = f"{ns}{p.namespace}:" if p.namespace else ns
            yield from _rutas(p, prefijo + str(p.pattern), nuevo_ns)
        elif isinstance(p, URLPattern) and p.name:
            yield f"{ns}{p.name}", prefijo + str(p.pattern)


def _concreta(patron: str) -> str | None:
    """La ruta con valores de ejemplo en sus parámetros; None para el admin de Django (rutas con regex)."""
    if patron.startswith("^") or "(?P" in patron or patron.startswith("admin/"):
        return None
    ruta = re.sub(r"<int:\w+>", "1", patron)
    ruta = re.sub(r"<(?:\w+:)?\w+>", "x", ruta)
    return "/" + ruta


def rutas_concretas():
    for nombre, patron in _rutas():
        url = _concreta(patron)
        if url:
            yield nombre, url


PARAMETROS_INVALIDOS = [
    {"desde": "2026-02-31", "hasta": "2026-02-30"},
    {"desde": "basura", "hasta": "x"},
    {"mes": "2026-13"}, {"mes": "0000-00"}, {"mes": "abc"}, {"anio": "99999", "mes": "13"}, {"anio": "x"},
    {"page": "abc"}, {"page": "-1"}, {"page": "999999"},
    {"base": "abc", "vendedor": "x", "empleado": "x", "cuenta": "x", "caja": "x", "tipo": "x", "estado": "x"},
    {"base": "99999999999999999999", "empleado": "99999999999999999999"},
    {"fecha": "2026-02-31", "dia": "2026-02-31", "semana": "x"},
    {"q": "\x00"}, {"texto": "'; drop table x; --"},
    {"formato": "excel", "desde": "2026-02-31"},
    {"periodo": "x", "rango": "x", "nivel": "9"},
]


@override_settings(SECURE_SSL_REDIRECT=False)
class MatrizAccesoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("inicializar_datos", verbosity=0)
        cls.usuarios = {rol: Usuario.objects.create_user(f"m_{rol.lower()}", password="x-Clave-Larga-123", rol=rol)
                        for rol in Rol.values}

    def _codigo(self, metodo, url, datos=None):
        try:
            return getattr(self.client, metodo)(url, datos or {}).status_code
        except Exception as e:  # noqa: BLE001 - se informa como fallo, con la excepción
            return f"{type(e).__name__}: {e}"[:200]

    def test_sin_sesion_nada_se_abre(self):
        abiertas = []
        for nombre, url in rutas_concretas():
            if nombre in PUBLICAS:
                continue
            for metodo in ("get", "post"):
                codigo = self._codigo(metodo, url)
                if codigo not in (302, 403, 405):
                    abiertas.append(f"{metodo.upper()} {url} -> {codigo}")
        self.assertEqual(abiertas, [])

    def test_ninguna_ruta_da_error_500_con_ningun_rol(self):
        matriz, errores = {}, []
        for nombre, url in rutas_concretas():
            fila = {}
            for rol, usuario in self.usuarios.items():
                self.client.force_login(usuario)
                fila[rol] = self._codigo("get", url)
                if fila[rol] == 405:
                    fila[f"POST {rol}"] = self._codigo("post", url)
            for clave, codigo in fila.items():
                if not isinstance(codigo, int) or codigo >= 500:
                    errores.append(f"{clave} {url} -> {codigo}")
            matriz[f"{nombre} {url}"] = fila
        if destino := os.environ.get("MATRIZ_ACCESO_SALIDA"):
            with open(destino, "w", encoding="utf-8") as f:
                json.dump(matriz, f, ensure_ascii=False, indent=1)
        self.assertEqual(errores, [])

    def test_filtros_invalidos_en_la_direccion_no_dan_error_500(self):
        errores = []
        for _nombre, url in rutas_concretas():
            if "/1/" in url or "/x/" in url:
                continue
            for rol, usuario in self.usuarios.items():
                self.client.force_login(usuario)
                if self._codigo("get", url) != 200:
                    continue
                for params in PARAMETROS_INVALIDOS:
                    codigo = self._codigo("get", url, params)
                    if not isinstance(codigo, int) or codigo >= 500:
                        errores.append(f"{rol} {url} {params} -> {codigo}")
        self.assertEqual(errores, [])

    def test_formularios_con_datos_basura_no_dan_error_500(self):
        """POST con valores sin sentido en los campos habituales (ids no numéricos, fechas imposibles, montos raros)."""
        campos = ["empresa", "base", "vendedor", "empleado", "cuenta", "caja", "material", "equipo", "usuario", "estado",
                  "accion", "cantidad", "minutos", "valor", "monto", "fecha", "desde", "hasta", "mes", "anio", "version",
                  "tipo", "motivo", "texto", "nota", "prioridad", "asignado_a", "responsable", "encargado", "ayudante",
                  "conciliado", "miembros", "destinatario", "programado_para", "hora", "categoria", "id", "pk"]
        basura = [{c: "abc" for c in campos}, {c: "2026-02-31" for c in campos}, {c: "-1" for c in campos},
                  {c: "1e309" for c in campos}, {c: "99999999999999999999" for c in campos}]
        errores = []
        for _nombre, url in rutas_concretas():
            for rol, usuario in self.usuarios.items():
                self.client.force_login(usuario)
                if self._codigo("get", url) not in (200, 405):
                    continue
                for datos in basura:
                    codigo = self._codigo("post", url, datos)
                    if not isinstance(codigo, int) or codigo >= 500:
                        errores.append(f"{rol} POST {url} {list(datos.values())[0]} -> {codigo}")
        self.assertEqual(errores, [], "\n".join(errores))

    def test_caracter_nulo_responde_400(self):
        self.client.force_login(self.usuarios[Rol.ADMINISTRADOR])
        self.assertEqual(self.client.get("/personal/empleados/", {"q": "ana\x00"}).status_code, 400)
        self.assertEqual(self.client.post("/notificaciones/marcar-leidas/", "x=%00",
                                          content_type="application/x-www-form-urlencoded").status_code, 400)
        self.assertEqual(self.client.get("/personal/empleados/", {"q": "ana"}).status_code, 200)


class FechaSeguraTests(TestCase):
    def test_fecha_imposible_es_none(self):
        from datetime import date

        from apps.core import validadores

        self.assertEqual(validadores.fecha("2026-02-28"), date(2026, 2, 28))
        for valor in ("2026-02-31", "2026-13-01", "basura", "", None):
            self.assertIsNone(validadores.fecha(valor), valor)
