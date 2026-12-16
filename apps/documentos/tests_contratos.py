"""
4.1 Gestión documental › Contratos generados a partir de plantillas.

    python manage.py test apps.documentos
"""
import io
import shutil
import tempfile
import zipfile
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from pypdf import PdfReader

from apps.core.models import Rol, Usuario
from apps.personal.models import Cargo, Empleado, HistorialSalario

from . import contratos, importar
from .forms import GenerarContratoForm
from .models import ContratoGenerado, PlantillaContrato

PLANTILLA = """# CONTRATO DE PRUEBA

Yo, **{{nombre_completo}}**, con {{tipo_identificacion}} No. {{identificacion}}, domiciliado en {{direccion}},
trabajaré como {{cargo}} desde el {{fecha_inicio_texto}} por {{salario}} ({{salario_en_letras}}).

Nacido el {{fecha_nacimiento}}.

______________________
{{nombre_completo}}
"""


def texto_pdf(contenido: bytes) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(contenido)).pages)


class FormatosTests(TestCase):
    def test_numero_y_dinero_en_letras(self):
        self.assertEqual(contratos.numero_en_letras(482), "CUATROCIENTOS OCHENTA Y DOS")
        self.assertEqual(contratos.numero_en_letras(100), "CIEN")
        self.assertEqual(contratos.numero_en_letras(1021), "MIL VEINTIUNO")
        self.assertEqual(contratos.numero_en_letras(21000), "VEINTIÚN MIL")
        self.assertEqual(contratos.numero_en_letras(1_500_000), "UN MILLÓN QUINIENTOS MIL")
        self.assertEqual(contratos.dinero_en_letras(Decimal("482.5")), "CUATROCIENTOS OCHENTA Y DOS DÓLARES CON 50/100")
        self.assertEqual(contratos.dinero_en_letras(Decimal("1")), "UN DÓLAR CON 00/100")
        self.assertEqual(contratos.dinero_en_letras(Decimal("21")), "VEINTIÚN DÓLARES CON 00/100")
        self.assertEqual(contratos.dinero_en_letras(Decimal("531.25")), "QUINIENTOS TREINTA Y UN DÓLARES CON 25/100")

    def test_formatos_de_fecha_y_dinero(self):
        self.assertEqual(contratos.fecha_texto(date(2026, 11, 5)), "5 de noviembre de 2026")
        self.assertEqual(contratos.dinero(Decimal("1482")), "$ 1.482,00")

    def test_llenar_marca_faltantes_y_no_ejecuta_codigo(self):
        texto = contratos.llenar("Hola {{ nombres }} {{direccion}} {% debug %}", {"nombres": "Ana", "direccion": ""})
        self.assertEqual(texto, f"Hola Ana {contratos.FALTANTE} {{% debug %}}")
        # Un valor no puede activar formato (negrita) dentro del contrato.
        self.assertEqual(contratos.llenar("{{nombres}}", {"nombres": "**Ana**"}), "Ana")

    def test_variables_desconocidas(self):
        self.assertEqual(contratos.variables_desconocidas("{{nombres}} {{sueldo}}"), {"sueldo"})


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix="callflow-test-"))
class ContratosVistasTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("inicializar_datos", verbosity=0)
        cls.admin = Usuario.objects.create_user("admin1", "admin1@callflow.test", "clave-segura-123", rol=Rol.ADMINISTRADOR)
        cls.vendedor = Usuario.objects.create_user("vend1", "vend1@callflow.test", "clave-segura-123", rol=Rol.VENDEDOR)
        cls.empleado = Empleado.objects.create(
            identificacion="1710034065", nombres="María José", apellidos="Pérez Ñañez", direccion="Av. Amazonas y Colón",
            cargo=Cargo.objects.get(nombre="Asesor de ventas"), fecha_ingreso=date(2026, 11, 2),
        )
        HistorialSalario.objects.create(empleado=cls.empleado, salario_base=Decimal("482.00"), vigente_desde=date(2026, 11, 1))
        cls.plantilla = PlantillaContrato.objects.create(nombre="Contrato prueba", contenido=PLANTILLA,
                                                         campos_variables=sorted(contratos.variables_en(PLANTILLA)))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.client.force_login(self.admin)

    def datos(self, **cambios):
        return {"plantilla": self.plantilla.pk, "fecha_inicio": "2026-11-02", "fecha_fin": "", "salario": "482.00"} | cambios

    def test_plantilla_de_ejemplo_disponible(self):
        ejemplo = PlantillaContrato.objects.get(nombre__contains="EJEMPLO")
        self.assertTrue(ejemplo.activa)
        self.assertFalse(contratos.variables_desconocidas(ejemplo.contenido))

    def test_ficha_ofrece_generar_con_datos_sugeridos(self):
        ficha = self.client.get(reverse("personal:empleado_detalle", args=[self.empleado.pk]))
        self.assertContains(ficha, 'data-pestana="contratos"')
        form = ficha.context["contrato_form"]
        self.assertEqual(form.initial["fecha_inicio"], date(2026, 11, 2))
        self.assertEqual(form.initial["salario"], Decimal("482.00"))  # sale del historial de salario

    def test_vista_previa_con_datos_reales_y_aviso_de_faltantes(self):
        respuesta = self.client.post(reverse("documentos:contrato_vista_previa", args=[self.empleado.pk]), self.datos())
        self.assertContains(respuesta, "<strong>María José Pérez Ñañez</strong>", html=False)
        self.assertContains(respuesta, "CUATROCIENTOS OCHENTA Y DOS DÓLARES CON 00/100")
        self.assertContains(respuesta, "2 de noviembre de 2026")
        self.assertContains(respuesta, "fecha de nacimiento")  # la ficha no la tiene: se avisa
        self.assertFalse(ContratoGenerado.objects.exists())  # la vista previa no guarda nada

    def test_genera_pdf_y_lo_guarda_en_el_expediente(self):
        respuesta = self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos())
        self.assertRedirects(respuesta, reverse("personal:empleado_detalle", args=[self.empleado.pk]) + "#contratos",
                             fetch_redirect_response=False)
        contrato = ContratoGenerado.objects.get()
        self.assertEqual(contrato.generado_por, self.admin)
        self.assertEqual(contrato.documento.tipo.codigo, "CONTRATO")
        self.assertEqual(contrato.documento.tipo_mime, "application/pdf")
        self.assertEqual(contrato.datos_utilizados["identificacion"], "1710034065")
        self.assertEqual(contrato.datos_utilizados["fecha_nacimiento"], "")
        texto = texto_pdf(contrato.documento.archivo.open("rb").read())
        for esperado in ("CONTRATO DE PRUEBA", "María José Pérez Ñañez", "1710034065", "Asesor de ventas", "$ 482,00"):
            self.assertIn(esperado, texto)
        self.assertIn(contratos.FALTANTE, texto)
        ficha = self.client.get(reverse("personal:empleado_detalle", args=[self.empleado.pk]))
        self.assertContains(ficha, reverse("documentos:ver", args=[contrato.documento.pk]))

    def test_contrato_a_plazo_exige_fecha_de_fin(self):
        Empleado.objects.filter(pk=self.empleado.pk).update(tipo_contrato="PLAZO_FIJO")
        self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos())
        self.assertFalse(ContratoGenerado.objects.exists())
        self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos(fecha_fin="2027-11-01"))
        self.assertEqual(ContratoGenerado.objects.get().fecha_fin, date(2027, 11, 1))

    def test_editar_plantilla_crea_version_y_conserva_la_anterior(self):
        self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos())
        respuesta = self.client.post(reverse("documentos:plantilla_editar", args=[self.plantilla.pk]), {
            "nombre": "Contrato prueba", "tipo_contrato": "", "contenido": "Nuevo texto para {{nombre_completo}}",
        })
        self.assertRedirects(respuesta, reverse("documentos:plantillas"), fetch_redirect_response=False)
        versiones = PlantillaContrato.objects.filter(nombre="Contrato prueba").order_by("version")
        self.assertEqual([(p.version, p.activa) for p in versiones], [(1, False), (2, True)])
        self.assertEqual(ContratoGenerado.objects.get().plantilla.version, 1)  # el contrato viejo no cambia

    def test_plantilla_rechaza_variables_inexistentes(self):
        respuesta = self.client.post(reverse("documentos:plantilla_nueva"), {
            "nombre": "Otra", "tipo_contrato": "", "contenido": "Hola {{nombre_completo}}, sueldo {{sueldo}}",
        })
        self.assertContains(respuesta, "Variables que no existen")
        self.assertFalse(PlantillaContrato.objects.filter(nombre="Otra").exists())

    def test_vista_previa_de_plantilla_usa_datos_de_ejemplo(self):
        respuesta = self.client.post(reverse("documentos:plantilla_vista_previa"), {"contenido": "# Título\n\nHola {{nombre_completo}}"})
        self.assertContains(respuesta, '<h3 class="titulo-contrato">Título</h3>', html=False)
        self.assertContains(respuesta, "María José Pérez Ñañez")

    def test_vista_previa_escapa_html(self):
        respuesta = self.client.post(reverse("documentos:plantilla_vista_previa"), {"contenido": "<script>alert(1)</script> {{nombres}}"})
        self.assertNotContains(respuesta, "<script>alert(1)</script>", html=False)

    def test_vendedor_no_genera_contratos_ni_ve_plantillas(self):
        self.client.force_login(self.vendedor)
        self.assertEqual(self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos()).status_code, 403)
        self.assertEqual(self.client.get(reverse("documentos:plantillas")).status_code, 403)


    def test_admin_elimina_un_contrato_que_ya_no_usa(self):
        self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos())
        self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos(fecha_inicio="2026-12-01"))
        viejo, nuevo = ContratoGenerado.objects.order_by("creado_en")
        ficha = self.client.get(reverse("personal:empleado_detalle", args=[self.empleado.pk]))
        self.assertContains(ficha, reverse("documentos:contrato_eliminar", args=[viejo.pk]))
        respuesta = self.client.post(reverse("documentos:contrato_eliminar", args=[viejo.pk]))
        self.assertRedirects(respuesta, reverse("personal:empleado_detalle", args=[self.empleado.pk]) + "#contratos",
                             fetch_redirect_response=False)
        self.assertEqual(list(ContratoGenerado.objects.all()), [nuevo])
        viejo.documento.refresh_from_db()
        self.assertTrue(viejo.documento.eliminado)  # sale del expediente; el archivo se conserva
        self.assertEqual(self.client.get(reverse("documentos:contrato_eliminar", args=[nuevo.pk])).status_code, 405)

    def test_vendedor_no_elimina_contratos(self):
        self.client.post(reverse("documentos:contrato_generar", args=[self.empleado.pk]), self.datos())
        contrato = ContratoGenerado.objects.get()
        self.client.force_login(self.vendedor)
        self.assertEqual(self.client.post(reverse("documentos:contrato_eliminar", args=[contrato.pk])).status_code, 403)
        self.assertTrue(ContratoGenerado.objects.filter(pk=contrato.pk).exists())


class PlantillasDeLaEmpresaTests(TestCase):
    """Contratos de servicios profesionales (asesores de ventas) e imagen corporativa, con el formato de sus Word."""

    @classmethod
    def setUpTestData(cls):
        from apps.documentos.models import PlantillaContrato
        from apps.personal.models import Cargo, Empleado

        call_command("inicializar_datos", verbosity=0)
        cls.asesor = Empleado.objects.create(identificacion="1721129789", nombres="Jonathan Rodrigo", apellidos="Quintana Chamba",
                                             cargo=Cargo.objects.get(nombre="Asesor de ventas"), fecha_ingreso=date(2026, 11, 5))
        cls.imagen = Empleado.objects.create(identificacion="0930556048", nombres="María José", apellidos="Pérez Ñañez",
                                             cargo=Cargo.objects.get(nombre="Imagen corporativa"), fecha_ingreso=date(2026, 11, 9))
        cls.servicios = PlantillaContrato.objects.get(nombre="Contrato de servicios profesionales bajo comisiones")
        cls.imagen_corporativa = PlantillaContrato.objects.get(nombre="Contrato de servicios profesionales de imagen corporativa y visual")

    def test_cada_cargo_propone_su_plantilla(self):
        from apps.documentos.forms import GenerarContratoForm

        self.assertEqual(GenerarContratoForm(empleado=self.asesor).initial["plantilla"], self.servicios)
        self.assertEqual(GenerarContratoForm(empleado=self.imagen).initial["plantilla"], self.imagen_corporativa)

    def test_servicios_profesionales_se_llena_con_la_ficha(self):
        datos = contratos.datos_del_empleado(self.asesor, fecha_inicio=date(2026, 11, 5), fecha_fin=None, salario=Decimal("400"))
        texto = contratos.llenar(self.servicios.contenido, datos)
        self.assertEqual(contratos.faltantes(self.servicios.contenido, datos), [])
        for esperado in ("**QUINTANA CHAMBA JONATHAN RODRIGO**", "pasaporte Nº **1721129789**", "retribución económica de $400,",
                         "| Pago Base $400 |", "Quito D.M., 05 de noviembre del 2026.", "**CÉDULA Nº 1721129789**"):
            self.assertIn(esperado, texto)
        pdf = PdfReader(io.BytesIO(contratos.generar_pdf(texto, estilo=self.servicios.estilo)))
        self.assertIn("QUINTANA CHAMBA JONATHAN", pdf.pages[0].extract_text())

    def test_imagen_corporativa_se_llena_con_la_ficha(self):
        datos = contratos.datos_del_empleado(self.imagen, fecha_inicio=date(2026, 11, 9), fecha_fin=date(2027, 2, 8), salario=Decimal("300"))
        texto = contratos.llenar(self.imagen_corporativa.contenido, datos)
        self.assertEqual(contratos.faltantes(self.imagen_corporativa.contenido, datos), [])
        for esperado in ("a los 09 días del mes de noviembre del año dos mil veintiséis", "la señorita PÉREZ ÑAÑEZ MARÍA JOSÉ portadora",
                         "pasaporte Nº 093055604-8", "duración de 3 meses", "$300 trescientos dólares de los Estados Unidos de América",
                         "del año 2026."):
            self.assertIn(esperado, texto)
        pdf = PdfReader(io.BytesIO(contratos.generar_pdf(texto, estilo=self.imagen_corporativa.estilo)))
        self.assertIn("093055604-8", "".join(p.extract_text() for p in pdf.pages))

    def test_formatos_y_bloques(self):
        self.assertEqual(contratos.con_guion("1721129789"), "172112978-9")
        self.assertEqual(contratos.plazo_en_meses(date(2026, 11, 9), date(2027, 2, 8)), "3")
        self.assertEqual(contratos.plazo_en_meses(date(2026, 11, 9), None), "")
        self.assertEqual(contratos.dinero_corto(Decimal("1300")), "$1.300")
        self.assertEqual(contratos.dinero_en_letras_texto(Decimal("300.50")), "trescientos dólares con 50/100 de los Estados Unidos de América")
        texto = "# A\n# B\n\n## Cláusula\n\n1.1 Texto\n\n| a | b |\n| 1 | 2 |\n\n[[espacio]]\n\nFin"
        tipos = [t for t, _ in contratos.bloques(texto)]
        self.assertEqual(tipos, ["titulo", "clausula", "numeral", "tabla", "espacio", "parrafo"])



def docx(cuerpo: str) -> bytes:
    """Un .docx mínimo con el XML del cuerpo dado (lo que Word guarda en word/document.xml)."""
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f'<w:body>{cuerpo}</w:body></w:document>')
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as zip_:
        zip_.writestr("[Content_Types].xml", "<Types/>")
        zip_.writestr("word/document.xml", xml)
    return salida.getvalue()


class ImportarYRenombrarTests(TestCase):
    """Subir un contrato que ya existe al editor y cambiar el nombre de una plantilla."""

    @classmethod
    def setUpTestData(cls):
        call_command("inicializar_datos", verbosity=0)
        cls.admin = Usuario.objects.create_user("admin2", "admin2@callflow.test", "clave-segura-123", rol=Rol.ADMINISTRADOR)
        cls.vendedor = Usuario.objects.create_user("vend2", "vend2@callflow.test", "clave-segura-123", rol=Rol.VENDEDOR)
        cls.plantilla = PlantillaContrato.objects.create(nombre="Contrato prueba", contenido=PLANTILLA,
                                                         campos_variables=sorted(contratos.variables_en(PLANTILLA)))

    def setUp(self):
        self.client.force_login(self.admin)

    def subir(self, nombre, contenido, tipo="application/octet-stream"):
        return self.client.post(reverse("documentos:plantilla_importar"),
                                {"archivo": SimpleUploadedFile(nombre, contenido, content_type=tipo)})

    def test_word_conserva_titulos_negritas_y_tablas(self):
        cuerpo = (
            '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>Contrato de servicios</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>PRIMERA: Objeto</w:t></w:r></w:p>'
            '<w:p><w:r><w:t xml:space="preserve">Comparece </w:t></w:r>'
            '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">JUAN PÉREZ </w:t></w:r>'
            '<w:r><w:rPr><w:b w:val="0"/></w:rPr><w:t>con cédula 1710034065.</w:t></w:r></w:p>'
            '<w:p/>'
            '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:t>CLÁUSULAS</w:t></w:r></w:p>'
            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cargo</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>Asesor | ventas</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        )
        antes = PlantillaContrato.objects.count()
        respuesta = self.subir("Contrato_asesor.docx", docx(cuerpo))
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.json()
        self.assertEqual(datos["texto"], (
            "# Contrato de servicios\n\n## PRIMERA: Objeto\n\nComparece **JUAN PÉREZ** con cédula 1710034065.\n\n"
            "# CLÁUSULAS\n\n| Cargo | Asesor / ventas |"
        ))
        self.assertEqual(datos["nombre"], "Contrato asesor")
        # Así cargado se ve igual que escrito a mano: título, cláusula, negrita y tabla.
        tipos = [t for t, _ in contratos.bloques(datos["texto"])]
        self.assertEqual(tipos, ["titulo", "clausula", "parrafo", "titulo", "tabla"])
        self.assertEqual(PlantillaContrato.objects.count(), antes)  # no guarda nada

    def test_pdf_une_los_renglones_de_cada_parrafo(self):
        texto = "# CONTRATO\n\n" + ("Las partes acuerdan las condiciones de este contrato de trabajo " * 4).strip() + "."
        respuesta = self.subir("contrato.pdf", contratos.generar_pdf(texto), "application/pdf")
        self.assertEqual(respuesta.status_code, 200)
        importado = respuesta.json()["texto"]
        self.assertIn("CONTRATO", importado)
        parrafo = [b for b in importado.split("\n\n") if b.startswith("Las partes")]
        self.assertEqual(len(parrafo), 1)  # el párrafo cortado en varios renglones vuelve a ser uno
        self.assertTrue(parrafo[0].endswith("contrato de trabajo."))

    def test_texto_plano_en_utf8_y_en_ansi(self):
        for codificacion in ("utf-8", "cp1252"):
            respuesta = self.subir("contrato.txt", "Cláusula única: el señor {{nombre_completo}}.".encode(codificacion))
            self.assertEqual(respuesta.json()["texto"], "Cláusula única: el señor {{nombre_completo}}.")
            self.assertEqual(respuesta.json()["variables"], 1)

    def test_rechaza_archivos_que_no_puede_leer(self):
        casos = [
            ("viejo.doc", b"\xd0\xcf\x11\xe0", "guárdelo como .docx"),
            ("foto.png", b"\x89PNG", "Suba un archivo de Word"),
            ("dañado.docx", b"no es un zip", "No se pudo abrir el Word"),
            ("dañado.pdf", b"%PDF-1.4 basura", "No se pudo abrir el PDF"),
            ("vacio.docx", docx("<w:p/>"), "no tiene texto"),
        ]
        for nombre, contenido, mensaje in casos:
            with self.subTest(nombre):
                respuesta = self.subir(nombre, contenido)
                self.assertEqual(respuesta.status_code, 400)
                self.assertIn(mensaje, respuesta.json()["error"])
        self.assertEqual(self.client.post(reverse("documentos:plantilla_importar")).status_code, 400)

    def test_word_con_document_xml_enorme_se_rechaza_sin_leerlo(self):
        salida = io.BytesIO()
        with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as zip_:
            zip_.writestr("word/document.xml", b" " * (importar.XML_MAXIMO + 1))
        respuesta = self.subir("bomba.docx", salida.getvalue())
        self.assertEqual(respuesta.status_code, 400)
        self.assertIn("demasiado grande", respuesta.json()["error"])

    def test_editor_ofrece_subir_documento(self):
        respuesta = self.client.get(reverse("documentos:plantilla_nueva"))
        self.assertContains(respuesta, "Subir documento")
        self.assertContains(respuesta, reverse("documentos:plantilla_importar"))
        # Tras cargar un documento sin datos se avisa que aún no se puede guardar, y un dato no se inserta
        # sin que el usuario haya hecho clic donde va (antes caía al principio del contrato).
        self.assertContains(respuesta, "todavía no se puede guardar")
        self.assertContains(respuesta, "Primero haga clic en el texto")

    def test_cambiar_nombre_no_crea_version_y_arrastra_las_anteriores(self):
        self.client.post(reverse("documentos:plantilla_editar", args=[self.plantilla.pk]), {
            "nombre": "Contrato prueba", "tipo_contrato": "", "contenido": "Versión 2 para {{nombre_completo}}",
        })
        activa = PlantillaContrato.objects.get(activa=True, nombre="Contrato prueba")
        respuesta = self.client.post(reverse("documentos:plantilla_renombrar", args=[activa.pk]), {"nombre": "  Contrato   asesores "})
        self.assertRedirects(respuesta, reverse("documentos:plantillas"), fetch_redirect_response=False)
        versiones = PlantillaContrato.objects.filter(nombre="Contrato asesores").order_by("version")
        self.assertEqual([(p.version, p.activa) for p in versiones], [(1, False), (2, True)])
        self.assertFalse(PlantillaContrato.objects.filter(nombre="Contrato prueba").exists())
        self.assertContains(self.client.get(reverse("documentos:plantillas")), "Contrato asesores")

    def test_cambiar_nombre_en_el_editor_continua_la_numeracion(self):
        self.client.post(reverse("documentos:plantilla_editar", args=[self.plantilla.pk]), {
            "nombre": "Contrato nuevo", "tipo_contrato": "", "contenido": "Texto para {{nombre_completo}}",
        })
        versiones = PlantillaContrato.objects.filter(nombre="Contrato nuevo").order_by("version")
        self.assertEqual([(p.version, p.activa) for p in versiones], [(1, False), (2, True)])

    def test_no_permite_un_nombre_que_ya_usa_otra_plantilla(self):
        otra = PlantillaContrato.objects.create(nombre="Otra", contenido=PLANTILLA, activa=True)
        # Una versión vieja también ocupa el nombre: reusarlo chocaría con su numeración.
        PlantillaContrato.objects.create(nombre="Retirada", contenido=PLANTILLA, activa=False)
        for nombre in ("contrato PRUEBA", "Retirada", "", "x" * 101):
            with self.subTest(nombre):
                self.client.post(reverse("documentos:plantilla_renombrar", args=[otra.pk]), {"nombre": nombre})
                self.assertEqual(PlantillaContrato.objects.get(pk=otra.pk).nombre, "Otra")
        respuesta = self.client.post(reverse("documentos:plantilla_nueva"), {
            "nombre": "Retirada", "tipo_contrato": "", "contenido": "Hola {{nombre_completo}}",
        })
        self.assertContains(respuesta, "Ya existe una plantilla con ese nombre")
        # Cambiar solo mayúsculas del propio nombre sí se puede.
        self.client.post(reverse("documentos:plantilla_renombrar", args=[otra.pk]), {"nombre": "OTRA"})
        self.assertEqual(PlantillaContrato.objects.get(pk=otra.pk).nombre, "OTRA")

    def test_vendedor_no_importa_ni_renombra(self):
        self.client.force_login(self.vendedor)
        self.assertEqual(self.subir("c.txt", b"hola").status_code, 403)
        respuesta = self.client.post(reverse("documentos:plantilla_renombrar", args=[self.plantilla.pk]), {"nombre": "X"})
        self.assertEqual(respuesta.status_code, 403)
        self.assertEqual(PlantillaContrato.objects.get(pk=self.plantilla.pk).nombre, "Contrato prueba")


class BorrarPlantillaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("inicializar_datos", verbosity=0)
        cls.admin = Usuario.objects.create_user("admin3", "admin3@callflow.test", "clave-segura-123", rol=Rol.ADMINISTRADOR)
        cls.vendedor = Usuario.objects.create_user("vend3", "vend3@callflow.test", "clave-segura-123", rol=Rol.VENDEDOR)
        cls.empleado = Empleado.objects.create(
            identificacion="1710034065", nombres="María José", apellidos="Pérez Ñañez",
            cargo=Cargo.objects.get(nombre="Asesor de ventas"), fecha_ingreso=date(2026, 11, 2),
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.tmp = override_settings(MEDIA_ROOT=tempfile.mkdtemp())
        self.tmp.enable()

    def tearDown(self):
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)
        self.tmp.disable()

    def crear(self, nombre, **extra):
        return PlantillaContrato.objects.create(nombre=nombre, contenido=PLANTILLA, **extra)

    def borrar(self, plantilla):
        return self.client.post(reverse("documentos:plantilla_borrar", args=[plantilla.pk]))

    def test_sin_contratos_se_borra_con_todas_sus_versiones(self):
        self.crear("Borrador", version=1, activa=False)
        activa = self.crear("Borrador", version=2)
        respuesta = self.borrar(activa)
        self.assertRedirects(respuesta, reverse("documentos:plantillas"), fetch_redirect_response=False)
        self.assertFalse(PlantillaContrato.objects.filter(nombre="Borrador").exists())
        # El nombre queda libre para crear otra.
        self.client.post(reverse("documentos:plantilla_nueva"), {"nombre": "Borrador", "tipo_contrato": "", "contenido": "Hola {{nombre_completo}}"})
        self.assertTrue(PlantillaContrato.objects.filter(nombre="Borrador", activa=True).exists())

    def test_con_contratos_se_archiva_y_los_contratos_no_cambian(self):
        vieja = self.crear("Usada", version=1)
        contrato = contratos.generar_contrato(self.empleado, vieja, fecha_inicio=date(2026, 11, 2), fecha_fin=None,
                                              salario=Decimal("400"), usuario=self.admin)
        PlantillaContrato.objects.filter(pk=vieja.pk).update(activa=False)
        activa = self.crear("Usada", version=2)  # la versión activa no tiene contratos, la anterior sí
        lista = self.client.get(reverse("documentos:plantillas"))
        self.assertContains(lista, "esos contratos no cambian y la plantilla se guarda archivada")
        self.borrar(activa)
        self.assertEqual(PlantillaContrato.objects.filter(nombre="Usada").count(), 2)
        self.assertFalse(PlantillaContrato.objects.filter(nombre="Usada", activa=True).exists())
        contrato.refresh_from_db()
        self.assertEqual(contrato.plantilla_id, vieja.pk)
        lista = self.client.get(reverse("documentos:plantillas"))
        self.assertNotIn(activa, lista.context["plantillas"])
        self.assertNotContains(lista, reverse("documentos:plantilla_editar", args=[activa.pk]))
        self.assertNotIn(activa, GenerarContratoForm(empleado=self.empleado).fields["plantilla"].queryset)

    def test_solo_por_post_y_con_permiso(self):
        plantilla = self.crear("Protegida")
        self.assertEqual(self.client.get(reverse("documentos:plantilla_borrar", args=[plantilla.pk])).status_code, 405)
        self.client.force_login(self.vendedor)
        self.assertEqual(self.borrar(plantilla).status_code, 403)
        self.assertTrue(PlantillaContrato.objects.filter(pk=plantilla.pk, activa=True).exists())
