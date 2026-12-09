"""
Inventario: SCRUM-25 registrar materiales, SCRUM-26 existencias y movimientos,
SCRUM-27 notificaciones por stock bajo.
"""
from decimal import Decimal as D

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.test import TestCase
from django.urls import reverse

from apps.core.concurrencia import huella_actual
from apps.core.models import Notificacion, Rol, Usuario

from . import servicios
from .forms import MaterialForm
from .models import CategoriaMaterial, Material, MovimientoInventario

Tipo = MovimientoInventario.Tipo


class BaseInventario(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("inicializar_datos", verbosity=0)
        cls.admin = Usuario.objects.create_user("gabo.admin", None, "x", rol=Rol.ADMINISTRADOR)
        cls.admin2 = Usuario.objects.create_user("diego.mendoza", None, "x", rol=Rol.ADMINISTRADOR)
        cls.vendedor = Usuario.objects.create_user("vera.ventas", None, "x", rol=Rol.VENDEDOR)
        cls.papeleria = CategoriaMaterial.objects.get(nombre="Papelería")

    def material(self, nombre="Resma A4", minimo=5, inicial=D("20")):
        return servicios.crear_material(
            Material(nombre=nombre, categoria=self.papeleria, unidad_medida="RESMA", stock_minimo=minimo), inicial, self.admin)


class MaterialesTests(BaseInventario):
    """SCRUM-25"""

    def test_codigo_automatico_y_stock_inicial(self):
        resma = self.material()
        esferos = self.material("Esferos azules", inicial=None)
        self.assertEqual((resma.codigo, esferos.codigo), ("MAT-0001", "MAT-0002"))
        self.assertEqual(resma.stock_actual, 20)
        self.assertEqual(resma.movimientos.get().motivo, "Stock inicial")
        self.assertEqual(esferos.stock_actual, 0)
        self.assertFalse(esferos.movimientos.exists())

    def test_formulario_valida_nombre_repetido_y_categoria(self):
        self.material()
        self.client.force_login(self.admin)
        respuesta = self.client.post(reverse("inventario:material_crear"), {
            "nombre": "  resma   a4 ", "unidad_medida": "RESMA", "stock_minimo": "1"})
        form = respuesta.context["form"]
        self.assertIn("Ya existe el material", form.errors["nombre"][0])
        self.assertIn("categoria", form.errors)

    def test_crear_desde_la_pantalla_con_categoria_nueva(self):
        self.client.force_login(self.admin)
        respuesta = self.client.post(reverse("inventario:material_crear"), {
            "nombre": "Tóner HP 85A", "codigo": "", "categoria": "", "categoria_nueva": "Insumos de impresión",
            "unidad_medida": "UNIDAD", "stock_minimo": "2", "stock_inicial": "6", "descripcion": ""}, follow=True)
        toner = Material.objects.get(nombre="Tóner HP 85A")
        self.assertRedirects(respuesta, reverse("inventario:material_detalle", args=[toner.pk]))
        self.assertEqual((toner.categoria.nombre, toner.stock_actual), ("Insumos de impresión", 6))
        self.assertContains(respuesta, "registrado con el código MAT-0001")

    def test_editar_no_cambia_el_stock(self):
        resma = self.material()
        self.client.force_login(self.admin)
        self.client.post(reverse("inventario:material_editar", args=[resma.pk]), {
            "nombre": "Resma A4 75 g", "codigo": resma.codigo, "categoria": self.papeleria.pk,
            "unidad_medida": "RESMA", "stock_minimo": "8", "stock_actual": "999", "descripcion": ""}
            | huella_actual(MaterialForm, resma))
        resma.refresh_from_db()
        self.assertEqual((resma.nombre, resma.stock_minimo, resma.stock_actual), ("Resma A4 75 g", 8, 20))


class MovimientosTests(BaseInventario):
    """SCRUM-26"""

    def test_entradas_salidas_y_ajustes_actualizan_el_stock(self):
        resma = self.material()
        self.assertEqual(servicios.registrar_movimiento(resma, Tipo.SALIDA, D("7"), "Ventas", self.admin).stock_resultante, 13)
        self.assertEqual(servicios.registrar_movimiento(resma, Tipo.ENTRADA, D("10"), "Compra", self.admin).stock_resultante, 23)
        self.assertEqual(servicios.registrar_movimiento(resma, Tipo.AJUSTE_NEGATIVO, D("1"), "Resma mojada", self.admin).stock_resultante, 22)
        resma.refresh_from_db()
        self.assertEqual(resma.stock_actual, 22)
        self.assertEqual(resma.movimientos.count(), 4)

    def test_no_se_saca_mas_de_lo_que_hay(self):
        resma = self.material()
        with self.assertRaisesMessage(ValidationError, "Stock insuficiente"):
            servicios.registrar_movimiento(resma, Tipo.SALIDA, D("21"), "", self.admin)
        resma.refresh_from_db()
        self.assertEqual(resma.stock_actual, 20)

    def test_ajuste_exige_motivo_y_cantidad_positiva(self):
        resma = self.material()
        with self.assertRaisesMessage(ValidationError, "motivo"):
            servicios.registrar_movimiento(resma, Tipo.AJUSTE_POSITIVO, D("1"), " ", self.admin)
        with self.assertRaisesMessage(ValidationError, "mayor que cero"):
            servicios.registrar_movimiento(resma, Tipo.ENTRADA, D("0"), "", self.admin)

    def test_material_inactivo_no_admite_movimientos(self):
        resma = servicios.cambiar_estado(self.material())
        with self.assertRaisesMessage(ValidationError, "inactivo"):
            servicios.registrar_movimiento(resma, Tipo.ENTRADA, D("1"), "", self.admin)

    def test_los_movimientos_no_se_editan(self):
        resma = self.material()
        with self.assertRaises(DatabaseError), transaction.atomic():
            MovimientoInventario.objects.filter(material=resma).update(cantidad=1)

    def test_registrar_desde_la_pantalla(self):
        resma = self.material()
        self.client.force_login(self.admin)
        respuesta = self.client.post(reverse("inventario:movimiento_crear"), {
            "material": resma.pk, "tipo": "SALIDA", "cantidad": "3", "motivo": "Entrega al área de ventas"}, follow=True)
        self.assertRedirects(respuesta, reverse("inventario:material_detalle", args=[resma.pk]))
        self.assertContains(respuesta, "Stock de «Resma A4»: 17")
        self.assertContains(respuesta, "Entrega al área de ventas")
        respuesta = self.client.post(reverse("inventario:movimiento_crear"), {
            "material": resma.pk, "tipo": "SALIDA", "cantidad": "100", "motivo": ""})
        self.assertContains(respuesta, "Stock insuficiente")

    def test_lista_de_movimientos_con_filtros(self):
        resma, esferos = self.material(), self.material("Esferos", inicial=D("50"))
        servicios.registrar_movimiento(esferos, Tipo.SALIDA, D("5"), "x", self.admin)
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("inventario:movimientos"), {"material": esferos.pk, "tipo": "SALIDA"})
        self.assertEqual([m.material for m in respuesta.context["movimientos"]], [esferos])


class StockBajoTests(BaseInventario):
    """SCRUM-27"""

    def test_al_llegar_al_minimo_se_notifica_a_todos_los_administradores(self):
        resma = self.material(minimo=5)
        servicios.registrar_movimiento(resma, Tipo.SALIDA, D("10"), "", self.admin)  # 20 -> 10: aún no
        self.assertFalse(Notificacion.objects.filter(tipo="STOCK_BAJO").exists())
        servicios.registrar_movimiento(resma, Tipo.SALIDA, D("6"), "", self.admin)   # 10 -> 4: cruza el mínimo
        avisos = Notificacion.objects.filter(tipo="STOCK_BAJO")
        self.assertEqual(set(avisos.values_list("destinatario__username", flat=True)), {"gabo.admin", "diego.mendoza"})
        self.assertEqual(avisos.first().url, f"/inventario/materiales/{resma.pk}/")
        servicios.registrar_movimiento(resma, Tipo.SALIDA, D("1"), "", self.admin)   # sigue bajo: no repite el aviso
        self.assertEqual(avisos.count(), 2)

    def test_lista_avisa_y_filtra_el_stock_bajo(self):
        resma = self.material(minimo=5)
        self.material("Esferos", minimo=5, inicial=D("50"))
        servicios.registrar_movimiento(resma, Tipo.SALIDA, D("17"), "", self.admin)
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("inventario:materiales"))
        self.assertEqual(respuesta.context["resumen_planilla"]["reabastecer"], 1)  # quedan 3 de mínimo 5
        filtrado = self.client.get(reverse("inventario:materiales"), {"estado": "bajo"})
        self.assertEqual(list(filtrado.context["materiales"]), [resma])
        tablero = self.client.get(reverse("inicio"))
        self.assertContains(tablero, reverse("inventario:materiales") + "?estado=bajo")


class BodegaTests(BaseInventario):
    """Pantalla de bodega: niveles, indicadores y la ventana rápida de entradas y salidas."""
    HTMX = {"HTTP_HX_REQUEST": "true"}

    def test_nivel_del_material(self):
        resma = self.material(minimo=5)
        self.assertEqual((resma.nivel, resma.nivel_porcentaje, resma.minimo_porcentaje), ("ok", 100, 33))
        servicios.registrar_movimiento(resma, Tipo.SALIDA, D("16"), "", self.admin)
        self.assertEqual((resma.nivel, resma.nivel_porcentaje), ("bajo", 26))
        servicios.registrar_movimiento(resma, Tipo.SALIDA, D("4"), "", self.admin)
        self.assertEqual((resma.nivel, resma.nivel_porcentaje), ("agotado", 0))
        sin_minimo = self.material("Clips", minimo=0, inicial=D("3"))
        self.assertEqual((sin_minimo.nivel_porcentaje, sin_minimo.minimo_porcentaje), (100, None))
        self.assertEqual(servicios.cambiar_estado(sin_minimo).nivel, "inactivo")

    def test_indicadores_y_filtro_de_agotados(self):
        resma, esferos = self.material(minimo=5), self.material("Esferos", minimo=2, inicial=D("3"))
        servicios.registrar_movimiento(esferos, Tipo.SALIDA, D("3"), "", self.admin)
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("inventario:materiales"))
        resumen = respuesta.context["resumen"]
        self.assertEqual((resumen["activos"], resumen["bajos"], resumen["agotados"]), (2, 1, 1))
        self.assertEqual((resumen["entradas_semana"], resumen["salidas_semana"]), (2, 1))
        agotados = self.client.get(reverse("inventario:materiales"), {"estado": "agotados"})
        self.assertEqual(list(agotados.context["materiales"]), [esferos])
        parcial = self.client.get(reverse("inventario:materiales"), {"q": "resma"}, **self.HTMX)
        self.assertTemplateUsed(parcial, "inventario/_materiales_tabla.html")
        self.assertEqual(list(parcial.context["materiales"]), [resma])

    def test_ventana_rapida_registra_y_avisa(self):
        resma = self.material(minimo=5)
        self.client.force_login(self.admin)
        url = reverse("inventario:movimiento_rapido", args=[resma.pk])
        ventana = self.client.get(url, {"tipo": "ENTRADA"}, **self.HTMX)
        self.assertContains(ventana, "Resma A4")
        self.assertEqual(ventana.context["form"]["tipo"].value(), "ENTRADA")
        hecho = self.client.post(url, {"tipo": "SALIDA", "cantidad": "16", "motivo": "Entrega a TI"}, **self.HTMX)
        self.assertEqual(hecho.headers["HX-Trigger"], "inventarioActualizado")
        self.assertContains(hecho, "Stock de «Resma A4»: 4")
        self.assertContains(hecho, "tono-alerta")  # quedó bajo el mínimo
        resma.refresh_from_db()
        self.assertEqual(resma.stock_actual, 4)

    def test_ventana_rapida_muestra_errores_sin_guardar(self):
        resma = self.material()
        self.client.force_login(self.admin)
        url = reverse("inventario:movimiento_rapido", args=[resma.pk])
        respuesta = self.client.post(url, {"tipo": "SALIDA", "cantidad": "100"}, **self.HTMX)
        self.assertNotIn("HX-Trigger", respuesta.headers)
        self.assertContains(respuesta, "Stock insuficiente")
        respuesta = self.client.post(url, {"tipo": "AJUSTE_NEGATIVO", "cantidad": "1"}, **self.HTMX)
        self.assertContains(respuesta, "deben indicar el motivo")
        self.assertEqual(resma.movimientos.count(), 1)

    def test_ventana_rapida_desde_la_ficha_recarga(self):
        resma = self.material()
        self.client.force_login(self.admin)
        url = reverse("inventario:movimiento_rapido", args=[resma.pk])
        respuesta = self.client.post(url, {"tipo": "ENTRADA", "cantidad": "2", "origen": "detalle"}, **self.HTMX)
        self.assertEqual(respuesta.headers["HX-Refresh"], "true")
        ficha = self.client.get(reverse("inventario:material_detalle", args=[resma.pk]))
        self.assertContains(ficha, "Stock de «Resma A4»: 22")

    def test_sin_htmx_lleva_al_formulario_completo(self):
        resma = self.material()
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("inventario:movimiento_rapido", args=[resma.pk]), {"tipo": "ENTRADA"})
        self.assertRedirects(respuesta, reverse("inventario:movimiento_crear") + f"?material={resma.pk}&tipo=ENTRADA")

    def test_guardar_y_registrar_otro(self):
        resma = self.material()
        self.client.force_login(self.admin)
        respuesta = self.client.post(reverse("inventario:movimiento_crear"), {
            "material": resma.pk, "tipo": "ENTRADA", "cantidad": "1", "seguir": "1"})
        self.assertRedirects(respuesta, reverse("inventario:movimiento_crear") + "?tipo=ENTRADA")
        formulario = self.client.get(reverse("inventario:movimiento_crear"))
        self.assertIn(str(resma.pk), formulario.context["datos_materiales"])


class PermisosTests(BaseInventario):
    def test_vendedor_no_accede(self):
        resma = self.material()
        self.client.force_login(self.vendedor)
        for url in [reverse("inventario:materiales"), reverse("inventario:movimientos"),
                    reverse("inventario:material_detalle", args=[resma.pk]), reverse("inventario:movimiento_crear")]:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(self.client.get(reverse("inventario:movimiento_rapido", args=[resma.pk]),
                                         HTTP_HX_REQUEST="true").status_code, 403)
        self.assertEqual(self.client.post(reverse("inventario:movimiento_crear"),
                                          {"material": resma.pk, "tipo": "SALIDA", "cantidad": "1"}).status_code, 403)


class ListaUtilesTests(BaseInventario):
    """Lista y control de útiles: el mismo formato de la «Lista de pedidos» de la oficina, en Excel y PDF."""

    def setUp(self):
        self.resma = self.material("Papel bond A4", minimo=5, inicial=D("20"))
        self.cloro = servicios.crear_material(Material(nombre="Cloro", categoria=CategoriaMaterial.objects.get(nombre="Limpieza"),
                                                       unidad_medida="GALON", stock_minimo=1), D("3"), self.admin)

    def archivo(self, contenido, nombre):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(nombre, contenido)

    def excel_llenado(self, filas_extra=(), cambios=None):
        """Descarga la lista, cambia celdas como lo haría la persona y devuelve el .xlsx."""
        import io
        from datetime import date

        from openpyxl import load_workbook

        from . import lista_utiles
        contenido = lista_utiles.generar_excel(Material.objects.order_by("categoria__nombre", "nombre"),
                                               fecha=date(2026, 10, 6), responsable="Diego Mendoza")
        libro = load_workbook(io.BytesIO(contenido))
        hoja = libro[lista_utiles.HOJA_LISTA]
        for celda, valor in (cambios or {}).items():
            hoja[celda] = valor
        fila = 6 + Material.objects.count()
        for extra in filas_extra:
            for col, valor in zip("BCDEF", extra):
                hoja[f"{col}{fila}"] = valor
            fila += 1
        salida = io.BytesIO()
        libro.save(salida)
        return self.archivo(salida.getvalue(), "Lista de pedidos.xlsx")

    def test_excel_descargado_tiene_el_formato_de_la_oficina(self):
        import io

        from openpyxl import load_workbook

        from . import lista_utiles
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("inventario:lista_descargar", args=["xlsx"]))
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("attachment", respuesta["Content-Disposition"])
        libro = load_workbook(io.BytesIO(respuesta.content))
        self.assertEqual(libro.sheetnames[:2], ["Lista de Útiles", "Resumen"])
        hoja = libro["Lista de Útiles"]
        self.assertEqual(hoja["A1"].value, lista_utiles.TITULO)
        self.assertEqual([c.value for c in hoja[5]], lista_utiles.ENCABEZADOS)
        filas = {hoja[f"C{r}"].value: (hoja[f"B{r}"].value, hoja[f"D{r}"].value, hoja[f"E{r}"].value, hoja[f"F{r}"].value)
                 for r in (6, 7)}
        self.assertEqual(filas, {"Cloro": ("Limpieza", "Galón", 3, 1), "Papel bond A4": ("Papelería", "Resma", 20, 5)})
        self.assertEqual(hoja["H6"].value, '=IF(C6="","",IF(E6=0,"AGOTADO",IF(E6<=F6,"REABASTECER","OK")))')

    def test_pdf_descargado_se_puede_volver_a_cargar(self):
        from . import lista_utiles
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("inventario:lista_descargar", args=["pdf"]))
        self.assertEqual(respuesta["Content-Type"], "application/pdf")
        lista = lista_utiles.leer_archivo(self.archivo(respuesta.content, "lista.pdf"))
        self.assertEqual([(f.categoria, f.nombre, f.unidad, f.stock_actual, f.stock_minimo) for f in lista.filas],
                         [("Limpieza", "Cloro", "GALON", 3, 1), ("Papelería", "Papel bond A4", "RESMA", 20, 5)])
        self.assertEqual(lista.responsable, "gabo.admin")

    def test_lee_el_pdf_impreso_desde_excel(self):
        """Excel pega el N° a la categoría, corta «Fecha de control:» y parte los nombres largos en dos líneas."""
        from unittest import mock

        from . import lista_utiles
        texto = ("          LISTA Y CONTROL DE ÚTILES – OFICINA, CAFETERÍA Y LIMPIEZA\n\n"
                 "Fecha de         06/10/2026                Responsable:      Diego Mendoza          Multivisas / T&T\n\n"
                 "N°       Categoría           Útil / Producto                     Unidad            Stock actual        Stock mínimo\n"
                 "       1Oficina              Papel bond A4                       Resma                              0                 5\n"
                 "      25Limpieza             Fundas de basura grande y           Rollo                              2                 6\n"
                 "                             pequeña\n")
        pagina = mock.Mock(extract_text=mock.Mock(return_value=texto))
        with mock.patch("pypdf.PdfReader") as lector:
            lector.return_value = mock.Mock(is_encrypted=False, pages=[pagina])
            lista = lista_utiles.leer_archivo(self.archivo(b"%PDF", "lista.pdf"))
        self.assertEqual((lista.fecha.isoformat(), lista.responsable), ("2026-10-06", "Diego Mendoza"))
        self.assertEqual([(f.categoria, f.nombre, f.unidad, f.stock_actual) for f in lista.filas],
                         [("Oficina", "Papel bond A4", "RESMA", 0), ("Limpieza", "Fundas de basura grande y pequeña", "ROLLO", 2)])

    def test_cargar_excel_ajusta_stock_y_registra_productos_nuevos(self):
        from . import lista_utiles
        # fila 6 = Cloro, fila 7 = Papel bond A4
        archivo = self.excel_llenado(cambios={"E6": 1, "F6": 2, "E7": 25},
                                     filas_extra=[("Oficina", "Resaltadores", "Unidad", 12, 4), ("Oficina", "Clips", "Caja", None, None)])
        lista = lista_utiles.leer_archivo(archivo)
        self.assertEqual((lista.fecha.isoformat(), lista.responsable), ("2026-10-06", "Diego Mendoza"))
        plan = {p["nombre"]: p for p in servicios.planificar_lista(lista)}
        self.assertEqual({n: p["accion"] for n, p in plan.items()},
                         {"Cloro": "actualizar", "Papel bond A4": "actualizar", "Resaltadores": "nuevo", "Clips": "nuevo"})
        self.assertIn("Stock 3 → 1 (-2)", plan["Cloro"]["cambios"])

        totales = servicios.aplicar_lista(lista, self.admin)
        self.assertEqual((totales["nuevos"], totales["actualizados"], totales["ajustes"]), (2, 2, 2))
        self.cloro.refresh_from_db()
        self.resma.refresh_from_db()
        self.assertEqual((self.cloro.stock_actual, self.cloro.stock_minimo, self.resma.stock_actual), (1, 2, 25))
        ajuste = self.cloro.movimientos.order_by("-pk").first()
        self.assertEqual((ajuste.tipo, ajuste.cantidad), (Tipo.AJUSTE_NEGATIVO, 2))
        self.assertEqual(ajuste.motivo, "Conteo físico · lista de útiles del 06/10/2026 (Diego Mendoza)")
        resaltadores = Material.objects.get(nombre="Resaltadores")
        self.assertEqual((resaltadores.categoria.nombre, resaltadores.unidad_medida, resaltadores.stock_actual,
                          resaltadores.stock_minimo), ("Oficina", "UNIDAD", 12, 4))
        self.assertEqual(Material.objects.get(nombre="Clips").stock_actual, 0)

    def test_filas_con_error_no_se_cargan(self):
        from . import lista_utiles
        self.cloro.activo = False
        self.cloro.save()
        archivo = self.excel_llenado(filas_extra=[
            ("Oficina", "Grapas", "Docena", 1, 1), ("Oficina", "Tijeras", "Unidad", -1, 0),
            ("", "Regla", "Unidad", 1, 1), ("Oficina", "papel  bond a4", "Resma", 1, 1)])
        plan = {p["fila"]: p for p in servicios.planificar_lista(lista_utiles.leer_archivo(archivo))}
        self.assertEqual(plan[6]["accion"], "omitido")          # Cloro inactivo
        self.assertEqual(plan[7]["accion"], "sin_cambios")      # Papel bond A4
        self.assertIn("Unidad «Docena» no reconocida", plan[8]["errores"][0])
        self.assertIn("no puede ser negativo", plan[9]["errores"][0])
        self.assertIn("Falta la categoría", plan[10]["errores"][0])
        self.assertIn("repetido (también en la fila 7)", plan[11]["errores"][0])
        totales = servicios.aplicar_lista(lista_utiles.leer_archivo(self.excel_llenado()), self.admin)
        self.assertEqual(totales["ajustes"], 0)

    def test_archivo_que_no_es_la_lista(self):
        from openpyxl import Workbook

        from . import lista_utiles
        import io
        libro, salida = Workbook(), io.BytesIO()
        libro.active.append(["Nombre", "Cédula"])
        libro.save(salida)
        with self.assertRaisesMessage(ValidationError, "No se encontró la tabla de útiles"):
            lista_utiles.leer_archivo(self.archivo(salida.getvalue(), "otra.xlsx"))
        with self.assertRaisesMessage(ValidationError, "Excel (.xlsx) o en PDF"):
            lista_utiles.leer_archivo(self.archivo(b"x", "lista.csv"))

    def test_pantalla_revisar_y_confirmar(self):
        self.client.force_login(self.admin)
        url = reverse("inventario:lista_cargar")
        self.assertContains(self.client.get(url), "Descargar Excel")
        respuesta = self.client.post(url, {"archivo": self.excel_llenado(cambios={"E7": 18})})
        self.assertContains(respuesta, "Aplicar 1 cambio")
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.stock_actual, 20)  # la vista previa no cambia nada
        respuesta = self.client.post(url, {"confirmar": "1"}, follow=True)
        self.assertRedirects(respuesta, reverse("inventario:materiales"))
        self.assertContains(respuesta, "1 ajuste de stock")
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.stock_actual, 18)
        # la lista ya se aplicó: confirmar otra vez no repite los ajustes
        self.client.post(url, {"confirmar": "1"})
        self.assertEqual(self.resma.movimientos.count(), 2)

    def test_vendedor_no_descarga_ni_carga(self):
        self.client.force_login(self.vendedor)
        for url in [reverse("inventario:lista_descargar", args=["xlsx"]), reverse("inventario:lista_cargar")]:
            self.assertEqual(self.client.get(url).status_code, 403, url)


class ComprasDuracionTests(BaseInventario):
    """Duración de suministros: cada compra dura hasta el siguiente pedido del mismo material."""

    def setUp(self):
        from datetime import date

        self.hoy = date(2026, 11, 30)
        self.resma = self.material(inicial=None)

    def comprar(self, fecha, cantidad="10", sumar=False, **kw):
        from datetime import date

        return servicios.registrar_compra(self.resma, date.fromisoformat(fecha), D(cantidad), sumar_al_stock=sumar,
                                          usuario=self.admin, **kw)

    def test_compra_suma_al_stock_con_su_entrada(self):
        from django.utils import timezone

        compra = servicios.registrar_compra(self.resma, timezone.localdate(), D("12"), proveedor="Papelería Popular",
                                            usuario=self.admin)
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.stock_actual, 12)
        self.assertEqual(compra.movimiento.tipo, Tipo.ENTRADA)
        self.assertIn("Papelería Popular", compra.movimiento.motivo)

    def test_compra_solo_historial_no_toca_el_stock(self):
        compra = self.comprar("2026-09-01")
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.stock_actual, 0)
        self.assertIsNone(compra.movimiento)

    def test_fecha_futura_y_cantidad_invalida(self):
        from datetime import timedelta

        from django.utils import timezone

        with self.assertRaises(ValidationError):
            servicios.registrar_compra(self.resma, timezone.localdate() + timedelta(days=1), D("1"))
        with self.assertRaises(ValidationError):
            self.comprar("2026-09-01", cantidad="0")

    def test_duraciones_promedio_y_proximo_pedido(self):
        from datetime import date

        from .duracion import Estado, duracion_de

        self.comprar("2026-08-01", "10")
        self.comprar("2026-09-01", "20")  # la primera duró 31 días
        self.comprar("2026-09-30", "10")  # la segunda duró 29 días
        self.comprar("2026-11-01", "12")  # la tercera duró 32 días; la cuarta sigue en curso
        d = duracion_de(self.resma, hoy=self.hoy)
        self.assertEqual([c.dias for c in d.ciclos], [31, 29, 32, 29])
        self.assertEqual([c.en_curso for c in d.ciclos], [False, False, False, True])
        self.assertEqual(d.ciclos[1].siguiente_pedido, date(2026, 9, 30))
        self.assertEqual(d.ciclos[1].consumo_diario, D("0.69"))  # 20 resmas en 29 días
        self.assertEqual((d.promedio, d.mas_corta, d.mas_larga), (31, 29, 32))
        self.assertEqual(d.proximo_pedido, date(2026, 12, 2))
        self.assertEqual(d.cuando_pedir, "en 2 días")
        self.assertEqual(d.estado, Estado.PRONTO)  # lleva 29 de 31 días

    def test_estados(self):
        from datetime import date

        from .duracion import Estado, duracion_de

        self.comprar("2026-11-20")
        self.assertEqual(duracion_de(self.resma, hoy=self.hoy).estado, Estado.SIN_HISTORIAL)
        self.comprar("2026-11-25")  # duró 5 días; la nueva lleva 5 al 30/11
        self.assertEqual(duracion_de(self.resma, hoy=self.hoy).estado, Estado.PRONTO)
        self.assertEqual(duracion_de(self.resma, hoy=date(2026, 11, 26)).estado, Estado.EN_CURSO)
        self.assertEqual(duracion_de(self.resma, hoy=date(2026, 12, 5)).estado, Estado.VENCIDO)
        self.assertEqual(duracion_de(self.resma, hoy=date(2026, 12, 5)).cuando_pedir, "hace 5 días")

    def test_pantalla_registrar_y_ver(self):
        from django.utils import timezone

        self.client.force_login(self.admin)
        formulario = self.client.get(reverse("inventario:compra_crear") + f"?material={self.resma.pk}")
        self.assertEqual(formulario.context["form"]["material"].value(), self.resma.pk)
        self.assertContains(formulario, "Sumar la cantidad al stock")
        respuesta = self.client.post(reverse("inventario:compra_crear"), {
            "material": self.resma.pk, "fecha_compra": timezone.localdate().isoformat(), "cantidad": "8",
            "proveedor": "Distribuidora Norte", "sumar_al_stock": "on"})
        self.assertRedirects(respuesta, reverse("inventario:material_detalle", args=[self.resma.pk]))
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.stock_actual, 8)
        self.assertContains(self.client.get(reverse("inventario:compras")), "Resma A4")
        self.assertContains(self.client.get(reverse("inventario:material_detalle", args=[self.resma.pk])), "Distribuidora Norte")

    def test_editar_y_borrar(self):
        historial = self.comprar("2026-09-01")
        self.client.force_login(self.admin)
        self.client.post(reverse("inventario:compra_editar", args=[historial.pk]),
                         {"fecha_compra": "2026-09-03", "cantidad": "15", "proveedor": "", "observacion": ""})
        historial.refresh_from_db()
        self.assertEqual((str(historial.fecha_compra), historial.cantidad), ("2026-09-03", 15))
        self.client.post(reverse("inventario:compra_eliminar", args=[historial.pk]))
        self.assertFalse(self.resma.compras.exists())

        con_stock = self.comprar("2026-10-01", sumar=True)
        respuesta = self.client.get(reverse("inventario:compra_editar", args=[con_stock.pk]))
        self.assertNotIn("cantidad", respuesta.context["form"].fields)  # su entrada ya está en el libro
        self.client.post(reverse("inventario:compra_eliminar", args=[con_stock.pk]))
        self.assertTrue(self.resma.compras.filter(pk=con_stock.pk).exists())

    def test_descargas_excel_y_pdf(self):
        import io

        from openpyxl import load_workbook

        self.comprar("2026-10-01")
        self.comprar("2026-11-01")
        self.client.force_login(self.admin)
        excel = self.client.get(reverse("inventario:compras_descargar", args=["xlsx"]))
        self.assertEqual(excel.status_code, 200)
        libro = load_workbook(io.BytesIO(excel.content))
        self.assertEqual(libro.sheetnames, ["Resumen", "Compras"])
        self.assertEqual(libro["Resumen"]["B5"].value, "Resma A4")
        self.assertEqual(libro["Compras"]["H6"].value, 31)  # la compra de octubre duró 31 días
        pdf = self.client.get(reverse("inventario:compras_descargar", args=["pdf"]))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertEqual(self.client.get(reverse("inventario:compras_descargar", args=["doc"])).status_code, 404)

    def test_centro_de_reportes(self):
        self.comprar("2026-10-01")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("reportes:reporte", args=["inventario_duracion"])), "Resma A4")
        pdf = self.client.get(reverse("reportes:reporte_pdf", args=["inventario_duracion"]))
        self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_solo_administracion(self):
        self.client.force_login(self.vendedor)
        for nombre, args in [("compras", []), ("compra_crear", []), ("compras_descargar", ["xlsx"])]:
            self.assertEqual(self.client.get(reverse(f"inventario:{nombre}", args=args)).status_code, 403)


class PlanillaTests(BaseInventario):
    """Vista «Planilla» de la bodega con el formato del Excel «Lista y control de útiles»."""

    def test_estado_y_cantidad_a_comprar_como_el_excel(self):
        agotado = self.material("Clips", minimo=0, inicial=None)
        bajo = self.material("Grapas", minimo=5, inicial=D("3"))
        ok = self.material("Resma A4", minimo=5, inicial=D("20"))
        self.assertEqual([m.estado_lista for m in (agotado, bajo, ok)], ["AGOTADO", "REABASTECER", "OK"])
        self.assertEqual([m.cantidad_a_comprar for m in (agotado, bajo, ok)], [0, 2, 0])

    def test_pantalla_muestra_planilla_y_resumen(self):
        self.material("Grapas", minimo=5, inicial=D("3"))
        self.material("Clips", minimo=2, inicial=None)
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("inventario:materiales"))
        self.assertContains(respuesta, "LISTA Y CONTROL DE ÚTILES")
        self.assertContains(respuesta, "RESUMEN DE ABASTECIMIENTO")
        self.assertContains(respuesta, 'estado-reabastecer" data-celda="estado">REABASTECER')
        self.assertContains(respuesta, 'estado-agotado" data-celda="estado">AGOTADO')
        grapas = next(m for m in respuesta.context["planilla"] if m.nombre == "Grapas")
        self.assertEqual(grapas.ultimo_responsable, "gabo.admin")  # hizo la entrada «Stock inicial»
        self.assertIsNotNone(grapas.ultimo_registro)
        self.assertIsNone(grapas.ultima_compra)
        self.assertEqual(respuesta.context["resumen_categorias"],
                         [{"categoria": "Papelería", "total": 2, "reabastecer": 1, "agotados": 1}])



class PlanillaEditableTests(BaseInventario):
    """La planilla de existencias se edita como el Excel: cada fila se guarda sola."""

    def setUp(self):
        self.resma = self.material(minimo=5)  # 20 resmas
        self.client.force_login(self.admin)

    def guardar(self, material, **cambios):
        import json

        datos = {"categoria": material.categoria.nombre, "nombre": material.nombre, "unidad": material.unidad_medida,
                 "stock": str(material.stock_actual), "minimo": str(material.stock_minimo),
                 "stock_visto": str(material.stock_actual)} | cambios
        respuesta = self.client.post(reverse("inventario:planilla_guardar", args=[material.pk]), datos, HTTP_HX_REQUEST="true")
        self.assertEqual(respuesta.status_code, 200)
        return respuesta, json.loads(respuesta.headers["HX-Trigger"])["planillaFila"]

    def test_editar_datos_y_stock_registra_ajuste(self):
        respuesta, fila = self.guardar(self.resma, nombre="  Resma  A4 blanca ", categoria="Oficina", unidad="PAQUETE",
                                       minimo="8", stock="6")
        self.assertTrue(fila["ok"], fila)
        self.resma.refresh_from_db()
        self.assertEqual((self.resma.nombre, self.resma.categoria.nombre, self.resma.unidad_medida, self.resma.stock_minimo,
                          self.resma.stock_actual), ("Resma A4 blanca", "Oficina", "PAQUETE", 8, 6))
        ajuste = self.resma.movimientos.order_by("-pk").first()
        self.assertEqual((ajuste.tipo, ajuste.cantidad, ajuste.motivo), (Tipo.AJUSTE_NEGATIVO, 14, servicios.MOTIVO_PLANILLA))
        self.assertEqual(fila["calculado"]["comprar"], "2")
        self.assertEqual(fila["calculado"]["estado"], "REABASTECER")
        self.assertEqual(fila["calculado"]["responsable"], "gabo.admin")
        self.assertEqual(fila["valores"]["nombre"], "Resma A4 blanca")
        self.assertContains(respuesta, 'id="indicadores-bodega"')  # las cifras se repintan

    def test_fecha_de_compra_se_edita_en_la_planilla(self):
        """Columna «Comprado»: sin compras anota el stock como compra de historial; con compra corrige su fecha."""
        from datetime import date, timedelta

        from django.utils import timezone

        pantalla = self.client.get(reverse("inventario:materiales"))
        self.assertContains(pantalla, 'name="fecha_compra" value=""')

        _, fila = self.guardar(self.resma, fecha_compra="2026-11-03", compra="")
        self.assertTrue(fila["ok"], fila)
        compra = self.resma.compras.get()
        self.assertEqual((compra.fecha_compra, compra.cantidad, compra.movimiento_id, compra.observacion),
                         (date(2026, 11, 3), 20, None, servicios.MOTIVO_FECHA_PLANILLA))
        self.assertEqual(self.resma.movimientos.count(), 1)  # no suma al stock
        self.assertEqual((fila["valores"]["fecha_compra"], fila["valores"]["compra"]), ("2026-11-03", compra.pk))
        self.assertIn("fecha_compra", fila["corregir"])

        _, fila = self.guardar(self.resma, fecha_compra="2026-11-05", compra=str(compra.pk))
        self.assertTrue(fila["ok"], fila)
        compra.refresh_from_db()
        self.assertEqual(compra.fecha_compra, date(2026, 11, 5))
        self.assertEqual(self.resma.compras.count(), 1)

        # Vacía no borra; futura o con año mal escrito no se guarda.
        _, fila = self.guardar(self.resma, fecha_compra="", compra=str(compra.pk))
        self.assertTrue(fila["ok"])
        manana = timezone.localdate() + timedelta(days=1)
        _, fila = self.guardar(self.resma, fecha_compra=manana.isoformat(), compra=str(compra.pk))
        self.assertIn("futura", fila["errores"]["fecha_compra"])
        _, fila = self.guardar(self.resma, fecha_compra="0002-11-05", compra=str(compra.pk))
        self.assertIn("año", fila["errores"]["fecha_compra"])
        compra.refresh_from_db()
        self.assertEqual(compra.fecha_compra, date(2026, 11, 5))

    def test_fecha_de_compra_sin_stock_o_con_compra_nueva(self):
        vacio = self.material("Clips", inicial=None)
        _, fila = self.guardar(vacio, fecha_compra="2026-11-03", compra="")
        self.assertIn("cuánto hay en stock", fila["errores"]["fecha_compra"])
        self.assertFalse(vacio.compras.exists())
        # Stock y fecha en el mismo envío: primero entra el stock y con eso se anota la compra.
        _, fila = self.guardar(vacio, stock="7", fecha_compra="2026-11-03", compra="")
        self.assertTrue(fila["ok"], fila)
        self.assertEqual(vacio.compras.get().cantidad, 7)
        # Otra persona registró una compra mientras tanto: no se duplica.
        vacio.refresh_from_db()
        _, fila = self.guardar(vacio, fecha_compra="2026-11-04", compra="")
        self.assertIn("recargue", fila["errores"]["fecha_compra"])
        self.assertEqual(vacio.compras.count(), 1)

    def test_producto_nuevo_con_fecha_de_compra(self):
        import json

        r = self.client.post(reverse("inventario:planilla_agregar"),
                             {"categoria": "Papelería", "nombre": "Sobres", "unidad": "UNIDAD", "stock": "12", "minimo": "2",
                              "fecha_compra": "2026-11-20"}, HTTP_HX_REQUEST="true")
        self.assertTrue(json.loads(r.headers["HX-Trigger"])["planillaNueva"]["ok"])
        sobres = Material.objects.get(nombre="Sobres")
        self.assertEqual((sobres.stock_actual, sobres.compras.get().fecha_compra.isoformat()), (12, "2026-11-20"))

    def test_sin_cambio_de_stock_no_hay_movimiento(self):
        self.guardar(self.resma, minimo="3")
        self.assertEqual(self.resma.movimientos.count(), 1)  # solo el stock inicial

    def test_otro_movimiento_mientras_edita_no_se_pisa(self):
        servicios.registrar_movimiento(self.resma, Tipo.SALIDA, D("5"), "", self.admin2)  # ahora hay 15
        _, fila = self.guardar(self.resma, stock="30", stock_visto="20")
        self.assertFalse(fila["ok"])
        self.assertIn("ahora hay 15", fila["errores"]["stock"])
        self.assertEqual(fila["corregir"], ["stock", "stock_visto"])
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.stock_actual, 15)

    def test_errores_se_muestran_sin_guardar(self):
        self.material("Clips")
        _, fila = self.guardar(self.resma, nombre="clips")
        self.assertIn("Ya existe", fila["errores"]["nombre"])
        _, fila = self.guardar(self.resma, stock="-2", nombre="")
        self.assertEqual(set(fila["errores"]), {"stock"})
        _, fila = self.guardar(self.resma, categoria=" ")
        self.assertIn("categoría", fila["errores"]["categoria"])
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.nombre, "Resma A4")

    def test_producto_inactivo_no_se_edita(self):
        servicios.cambiar_estado(self.resma)
        _, fila = self.guardar(self.resma, minimo="1")
        self.assertIn("inactivo", fila["errores"]["__all__"])

    def test_agregar_producto_desde_la_ultima_fila(self):
        import json

        url = reverse("inventario:planilla_agregar")
        respuesta = self.client.post(url, {"categoria": "Cafetería", "nombre": "Café sello rojo", "unidad": "FUNDA",
                                           "stock": "3", "minimo": "2"}, HTTP_HX_REQUEST="true")
        eventos = json.loads(respuesta.headers["HX-Trigger"])
        self.assertTrue(eventos["planillaNueva"]["ok"])
        self.assertTrue(eventos["inventarioActualizado"])
        cafe = Material.objects.get(nombre="Café sello rojo")
        self.assertEqual((cafe.categoria.nombre, cafe.stock_actual, cafe.stock_minimo), ("Cafetería", 3, 2))
        sin_datos = json.loads(self.client.post(url, {"unidad": "UNIDAD"}, HTTP_HX_REQUEST="true").headers["HX-Trigger"])
        self.assertFalse(sin_datos["planillaNueva"]["ok"])
        self.assertIn("nombre", sin_datos["planillaNueva"]["errores"])

    def test_compre_registra_compra_y_entrada(self):
        from django.utils import timezone

        url = reverse("inventario:compra_rapida", args=[self.resma.pk])
        ventana = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertContains(ventana, "Compré · Resma A4")
        hecho = self.client.post(url, {"cantidad": "10", "fecha_compra": timezone.localdate().isoformat(),
                                       "proveedor": "Papelería Popular"}, HTTP_HX_REQUEST="true")
        self.assertEqual(hecho.headers["HX-Trigger"], "inventarioActualizado")
        self.assertContains(hecho, "Compra del")
        self.resma.refresh_from_db()
        self.assertEqual(self.resma.stock_actual, 30)
        self.assertEqual(self.resma.compras.get().proveedor, "Papelería Popular")
        self.assertRedirects(self.client.get(url), reverse("inventario:compra_crear") + f"?material={self.resma.pk}")

    def test_compre_con_fecha_pasada_muestra_el_dia_de_la_compra(self):
        """La entrada se anota hoy, pero la planilla y el historial muestran el día en que se compró."""
        from datetime import timedelta

        from django.utils import timezone

        hace_diez = timezone.localdate() - timedelta(days=10)
        url = reverse("inventario:compra_rapida", args=[self.resma.pk])
        ventana = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertContains(ventana, f'max="{timezone.localdate().isoformat()}"')
        self.assertContains(ventana, "data-dias-atras")
        hecho = self.client.post(url, {"cantidad": "4", "fecha_compra": hace_diez.isoformat(), "proveedor": ""},
                                 HTTP_HX_REQUEST="true")
        self.assertContains(hecho, f"Compra del {hace_diez:%d/%m/%Y}")
        self.assertEqual(self.resma.compras.get().fecha_compra, hace_diez)

        planilla = self.client.get(reverse("inventario:materiales"))
        fila = next(m for m in planilla.context["materiales"] if m.pk == self.resma.pk)
        self.assertEqual(fila.ultima_compra, hace_diez)
        self.assertEqual(timezone.localtime(fila.ultimo_registro).date(), timezone.localdate())
        self.assertContains(planilla, f'name="fecha_compra" value="{hace_diez.isoformat()}"')
        self.assertContains(planilla, f'data-celda="registrado">{timezone.localdate():%d/%m/%Y}<')
        historial = self.client.get(reverse("inventario:movimientos"))
        self.assertContains(historial, f"data-comprado>{hace_diez:%d/%m/%Y}<")
        self.assertContains(historial, f"{timezone.localdate():%d/%m/%Y} ")
        ficha = self.client.get(reverse("inventario:material_detalle", args=[self.resma.pk]))
        self.assertContains(ficha, "Registrado")

    def test_pantalla_y_filtros(self):
        self.material("Clips", minimo=2, inicial=D("1"))
        self.material("Grapas", minimo=2, inicial=None)
        pantalla = self.client.get(reverse("inventario:materiales"))
        self.assertContains(pantalla, f'data-fila="{self.resma.pk}"')
        self.assertContains(pantalla, "data-nueva")
        self.assertEqual(pantalla.context["resumen_planilla"]["reabastecer"], 1)
        self.assertEqual(pantalla.context["resumen_planilla"]["agotados"], 1)

        def nombres(filtros):
            return sorted(m.nombre for m in self.client.get(reverse("inventario:materiales"), filtros).context["materiales"])

        self.assertEqual(nombres({"estado": "reabastecer"}), ["Clips"])
        self.assertEqual(nombres({"estado": "agotados"}), ["Grapas"])
        self.assertEqual(nombres({"estado": "bajo"}), ["Clips", "Grapas"])

    def test_vendedor_no_edita(self):
        self.client.force_login(self.vendedor)
        self.assertEqual(self.client.post(reverse("inventario:planilla_guardar", args=[self.resma.pk]), {}).status_code, 403)
        self.assertEqual(self.client.post(reverse("inventario:planilla_agregar"), {}).status_code, 403)
        self.assertEqual(self.client.get(reverse("inventario:compra_rapida", args=[self.resma.pk])).status_code, 403)


class EliminarMaterialTests(BaseInventario):
    """Eliminar un material del inventario (no solo desactivarlo)."""

    def setUp(self):
        self.client.force_login(self.admin)

    def test_sin_historial_se_borra_del_todo(self):
        clips = self.material("Clips", inicial=None)
        self.assertTrue(servicios.eliminar_material(clips, self.admin))
        self.assertFalse(Material.todos.filter(pk=clips.pk).exists())

    def test_con_historial_sale_del_inventario_y_conserva_el_historial(self):
        from datetime import date

        resma = self.material()  # 20 resmas
        servicios.registrar_compra(resma, date(2026, 10, 1), D("5"), sumar_al_stock=False, usuario=self.admin)
        self.assertFalse(servicios.eliminar_material(resma, self.admin))
        guardado = Material.todos.get(pk=resma.pk)
        self.assertIsNotNone(guardado.eliminado_en)
        self.assertEqual((guardado.stock_actual, guardado.activo, guardado.eliminado_por), (0, False, self.admin))
        baja = guardado.movimientos.order_by("-pk").first()
        self.assertEqual((baja.tipo, baja.cantidad, baja.motivo), (Tipo.AJUSTE_NEGATIVO, 20, servicios.MOTIVO_ELIMINADO))
        # Desaparece de la bodega, de los inactivos, de los filtros, de la duración y su ficha ya no existe...
        self.assertFalse(Material.objects.filter(pk=resma.pk).exists())
        for estado in ("", "inactivos", "bajo"):
            pantalla = self.client.get(reverse("inventario:materiales"), {"estado": estado})
            self.assertNotIn(resma.pk, [m.pk for m in pantalla.context["materiales"]])
        self.assertEqual(self.client.get(reverse("inventario:material_detalle", args=[resma.pk])).status_code, 404)
        from .duracion import duraciones
        self.assertEqual(duraciones(), [])
        # ...pero su historial se sigue viendo, y el nombre queda libre.
        historial = self.client.get(reverse("inventario:movimientos"))
        self.assertContains(historial, "Material eliminado del inventario")
        self.assertContains(historial, "eliminado</span>")
        otra = self.material("Resma A4", inicial=None)
        self.assertNotEqual(otra.pk, resma.pk)

    def test_inactivo_con_stock_tambien_se_elimina(self):
        resma = self.material()
        servicios.cambiar_estado(resma)
        servicios.eliminar_material(resma, self.admin)
        self.assertEqual(Material.todos.get(pk=resma.pk).stock_actual, 0)

    def test_desde_la_planilla_y_desde_la_ficha(self):
        resma, clips = self.material(), self.material("Clips")
        pantalla = self.client.get(reverse("inventario:materiales"))
        self.assertContains(pantalla, reverse("inventario:material_eliminar", args=[resma.pk]))
        respuesta = self.client.post(reverse("inventario:material_eliminar", args=[resma.pk]), HTTP_HX_REQUEST="true")
        self.assertEqual(respuesta.headers["HX-Trigger"], "inventarioActualizado")
        self.assertContains(respuesta, "Se eliminó «Resma A4» del inventario")
        respuesta = self.client.post(reverse("inventario:material_eliminar", args=[clips.pk]))
        self.assertRedirects(respuesta, reverse("inventario:materiales"))
        self.assertFalse(Material.objects.exists())

    def test_solo_con_permiso(self):
        resma = self.material()
        self.client.force_login(self.vendedor)
        self.assertEqual(self.client.post(reverse("inventario:material_eliminar", args=[resma.pk])).status_code, 403)
        self.assertTrue(Material.objects.filter(pk=resma.pk).exists())

    def test_el_codigo_de_un_eliminado_no_se_reutiliza(self):
        resma = self.material()  # MAT-0001
        servicios.eliminar_material(resma, self.admin)
        self.assertEqual(self.material("Clips", inicial=None).codigo, "MAT-0002")
        form = MaterialForm({"codigo": "mat-0001", "nombre": "Grapas", "categoria": self.papeleria.pk,
                             "unidad_medida": "CAJA", "stock_minimo": "0"})
        self.assertIn("ya se usó", form.errors["codigo"][0])
