"""
Cuánto duran los suministros de la oficina.

Cada compra de un material dura desde su fecha de compra hasta la fecha del siguiente
pedido del mismo material. Con esas duraciones se saca el promedio, la más corta y la
más larga, y se estima cuándo tocará volver a pedir. La compra más reciente sigue «en
curso»: todavía no se sabe cuánto va a durar, solo los días que lleva.
"""
import io
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q
from django.utils import timezone

from .models import CompraSuministro, Material

# Cuando una compra lleva este porcentaje de su duración habitual, se avisa que pronto toca pedir.
UMBRAL_PRONTO = Decimal("0.8")


class Estado:
    SIN_HISTORIAL = "Primera compra registrada"
    EN_CURSO = "Dentro de lo normal"
    PRONTO = "Pronto toca pedir"
    VENCIDO = "Ya pasó su duración habitual"


@dataclass
class Ciclo:
    """Una compra y lo que duró (hasta el siguiente pedido) o lo que lleva si es la última."""
    compra: CompraSuministro
    siguiente_pedido: date | None  # None: es la compra en curso
    dias: int  # días que duró, o días que lleva si está en curso

    @property
    def en_curso(self) -> bool:
        return self.siguiente_pedido is None

    @property
    def consumo_diario(self) -> Decimal | None:
        """Aproximado: lo comprado repartido en los días que duró."""
        if self.en_curso or self.dias <= 0:
            return None
        return (self.compra.cantidad / self.dias).quantize(Decimal("0.01"), ROUND_HALF_UP)


@dataclass
class DuracionMaterial:
    material: Material
    ciclos: list = field(default_factory=list)  # de la compra más antigua a la más reciente
    hoy: date = None

    @property
    def cerrados(self) -> list:
        return [c for c in self.ciclos if not c.en_curso]

    @property
    def compras(self) -> int:
        return len(self.ciclos)

    @property
    def ultima(self) -> Ciclo:
        return self.ciclos[-1]

    @property
    def ultima_compra(self) -> date:
        return self.ultima.compra.fecha_compra

    @property
    def dias_desde_ultima(self) -> int:
        return self.ultima.dias

    @property
    def promedio(self) -> int | None:
        dias = [c.dias for c in self.cerrados]
        return round(sum(dias) / len(dias)) if dias else None

    @property
    def mas_corta(self) -> int | None:
        return min((c.dias for c in self.cerrados), default=None)

    @property
    def mas_larga(self) -> int | None:
        return max((c.dias for c in self.cerrados), default=None)

    @property
    def proximo_pedido(self) -> date | None:
        """Fecha estimada del siguiente pedido: la última compra más la duración promedio."""
        return self.ultima_compra + timedelta(days=self.promedio) if self.promedio is not None else None

    @property
    def dias_para_pedido(self) -> int | None:
        return (self.proximo_pedido - self.hoy).days if self.proximo_pedido else None

    @property
    def cuando_pedir(self) -> str:
        """«en 5 días», «hoy» o «hace 3 días» (si ya pasó la fecha estimada)."""
        dias = self.dias_para_pedido
        if dias is None:
            return ""
        if dias == 0:
            return "hoy"
        n = abs(dias)
        return f"{'en' if dias > 0 else 'hace'} {n} día{'s' if n != 1 else ''}"

    @property
    def estado(self) -> str:
        if self.promedio is None:
            return Estado.SIN_HISTORIAL
        if self.dias_desde_ultima > self.promedio:
            return Estado.VENCIDO
        if self.dias_desde_ultima >= self.promedio * UMBRAL_PRONTO:
            return Estado.PRONTO
        return Estado.EN_CURSO

    @property
    def nivel(self) -> str:
        """Para colorear: ok · pronto · vencido · nuevo."""
        return {Estado.SIN_HISTORIAL: "nuevo", Estado.EN_CURSO: "ok", Estado.PRONTO: "pronto",
                Estado.VENCIDO: "vencido"}[self.estado]


def ciclos_de(compras, hoy: date) -> list[Ciclo]:
    """Arma los ciclos de un material a partir de sus compras ordenadas de la más antigua a la más reciente."""
    ciclos = []
    for i, compra in enumerate(compras):
        siguiente = compras[i + 1].fecha_compra if i + 1 < len(compras) else None
        fin = siguiente or hoy
        ciclos.append(Ciclo(compra=compra, siguiente_pedido=siguiente, dias=max((fin - compra.fecha_compra).days, 0)))
    return ciclos


def duraciones(*, categoria=None, material=None, texto: str = "", hoy: date | None = None) -> list[DuracionMaterial]:
    """Duración de cada material que tiene al menos una compra registrada, ordenado por urgencia."""
    hoy = hoy or timezone.localdate()
    qs = (CompraSuministro.objects.filter(material__eliminado_en__isnull=True)
          .select_related("material__categoria", "registrado_por").order_by("fecha_compra", "pk"))
    if categoria:
        qs = qs.filter(material__categoria=categoria)
    if material:
        qs = qs.filter(material=material)
    if texto:
        qs = qs.filter(Q(material__nombre__icontains=texto) | Q(material__codigo__icontains=texto))
    por_material = defaultdict(list)
    for compra in qs:
        por_material[compra.material].append(compra)
    resultado = [DuracionMaterial(material=m, ciclos=ciclos_de(compras, hoy), hoy=hoy) for m, compras in por_material.items()]
    orden = {"vencido": 0, "pronto": 1, "ok": 2, "nuevo": 3}
    resultado.sort(key=lambda d: (orden[d.nivel], d.dias_para_pedido if d.dias_para_pedido is not None else 10**6,
                                  d.material.nombre.lower()))
    return resultado


def duracion_de(material: Material, hoy: date | None = None) -> DuracionMaterial | None:
    hoy = hoy or timezone.localdate()
    compras = list(material.compras.select_related("registrado_por").order_by("fecha_compra", "pk"))
    return DuracionMaterial(material=material, ciclos=ciclos_de(compras, hoy), hoy=hoy) if compras else None


def sin_compras(categoria=None):
    """Materiales activos que todavía no tienen ninguna compra registrada."""
    qs = Material.objects.filter(activo=True, compras__isnull=True).select_related("categoria").order_by("nombre")
    return qs.filter(categoria=categoria) if categoria else qs


# =========================================================================== reporte
def _dias(valor) -> str:
    if valor is None:
        return "—"
    return f"{valor} día" if valor == 1 else f"{valor} días"


def _cantidad(valor: Decimal) -> str:
    return f"{valor.normalize():f}".replace(".", ",")


def filas_resumen(lista) -> list[list]:
    return [[d.material.codigo, d.material.nombre, str(d.material.categoria), d.compras, d.ultima_compra,
             d.dias_desde_ultima, d.promedio, d.mas_corta, d.mas_larga, d.proximo_pedido, d.estado] for d in lista]


def filas_detalle(lista) -> list[list]:
    """Una fila por compra: cuándo se compró, cuánto, cuándo se volvió a pedir y cuánto duró."""
    filas = []
    for d in sorted(lista, key=lambda x: x.material.nombre.lower()):
        for c in reversed(d.ciclos):
            filas.append([d.material.codigo, d.material.nombre, c.compra.fecha_compra, c.compra.cantidad,
                          d.material.get_unidad_medida_display(), c.compra.proveedor, c.siguiente_pedido, c.dias,
                          "En curso" if c.en_curso else "Terminada", c.consumo_diario])
    return filas


ENCABEZADOS_RESUMEN = ["Código", "Material", "Categoría", "Compras", "Última compra", "Días desde la última",
                       "Duración promedio (días)", "Más corta (días)", "Más larga (días)", "Próximo pedido estimado", "Estado"]
ENCABEZADOS_DETALLE = ["Código", "Material", "Fecha de compra", "Cantidad", "Unidad", "Proveedor", "Nuevo pedido",
                       "Días", "Estado", "Consumo aprox. por día"]


def nombre_archivo(hoy: date, extension: str) -> str:
    return f"Duracion de suministros {hoy:%Y-%m-%d}.{extension}"


def generar_excel(lista, *, hoy: date, responsable: str, filtro: str = "") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    azul, azul_oscuro = "4472C4", "1F4E78"
    colores = {Estado.VENCIDO: "F4CCCC", Estado.PRONTO: "FFF2CC", Estado.EN_CURSO: "D9EAD3"}
    libro = Workbook()

    def hoja_con(hoja, titulo, encabezados, filas, anchos, fechas, estado_col=None):
        hoja.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(encabezados))
        hoja["A1"] = titulo
        hoja["A1"].font = Font(bold=True, size=14, color="FFFFFF")
        hoja["A1"].fill = PatternFill("solid", fgColor=azul_oscuro)
        hoja["A1"].alignment = Alignment(horizontal="center", vertical="center")
        hoja.row_dimensions[1].height = 24
        hoja["A2"] = f"Al {hoy:%d/%m/%Y} · Generado por {responsable}" + (f" · {filtro}" if filtro else "")
        hoja["A2"].font = Font(italic=True, color="5F6978")
        for col, texto in enumerate(encabezados, start=1):
            c = hoja.cell(4, col, texto)
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=azul)
            c.alignment = Alignment(vertical="center", wrap_text=True)
        hoja.row_dimensions[4].height = 32
        for r, fila in enumerate(filas, start=5):
            for col, valor in enumerate(fila, start=1):
                if isinstance(valor, Decimal):
                    valor = float(valor)
                c = hoja.cell(r, col, valor)
                if col in fechas and valor:
                    c.number_format = "dd/mm/yyyy"
            if estado_col and fila[estado_col - 1] in colores:
                hoja.cell(r, estado_col).fill = PatternFill("solid", fgColor=colores[fila[estado_col - 1]])
        for col, ancho in enumerate(anchos, start=1):
            hoja.column_dimensions[hoja.cell(4, col).column_letter].width = ancho
        hoja.freeze_panes = "C5"
        if filas:
            hoja.auto_filter.ref = f"A4:{hoja.cell(4, len(encabezados)).column_letter}{4 + len(filas)}"
        hoja.page_setup.orientation = "landscape"
        hoja.page_setup.fitToWidth, hoja.page_setup.fitToHeight = 1, 0
        hoja.sheet_properties.pageSetUpPr.fitToPage = True

    resumen = libro.active
    resumen.title = "Resumen"
    hoja_con(resumen, "DURACIÓN DE SUMINISTROS · RESUMEN", ENCABEZADOS_RESUMEN, filas_resumen(lista),
             [11, 32, 16, 10, 13, 12, 13, 11, 11, 14, 26], fechas={5, 10}, estado_col=11)
    detalle = libro.create_sheet("Compras")
    hoja_con(detalle, "DURACIÓN DE SUMINISTROS · CADA COMPRA", ENCABEZADOS_DETALLE, filas_detalle(lista),
             [11, 32, 13, 10, 11, 22, 13, 8, 11, 13], fechas={3, 7})
    nota = len(filas_detalle(lista)) + 6
    detalle.cell(nota, 1, "Cada compra dura desde su fecha hasta el nuevo pedido del mismo material. "
                          "La última compra de cada material sigue en curso: se muestran los días que lleva.").font = Font(italic=True)

    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


def generar_pdf(lista, *, hoy: date, usuario, filtro: str = "") -> bytes:
    from apps.reportes.catalogo import Columna, Tabla
    from apps.reportes.pdf import DocumentoPDF

    pdf = DocumentoPDF("Duración de suministros", f"Al {hoy:%d/%m/%Y}", filtro, usuario, horizontal=True)
    pdf.subtitulo("Resumen por material")
    pdf.tabla(tabla_resumen(lista, hoy))
    pdf.ln(4)
    pdf.subtitulo("Cada compra y lo que duró")
    pdf.tabla(Tabla(
        columnas=[Columna("Código", peso=.8), Columna("Material", peso=2.2), Columna("Compra", "fecha", .9),
                  Columna("Cantidad", "cantidad", .8), Columna("Unidad", peso=.8), Columna("Proveedor", peso=1.4),
                  Columna("Nuevo pedido", "fecha", .9), Columna("Días", "entero", .6), Columna("Estado", peso=.8),
                  Columna("Consumo/día", "cantidad", .9)],
        filas=filas_detalle(lista), vacio="No hay compras registradas.",
        notas=["Cada compra dura desde su fecha hasta el nuevo pedido del mismo material. La compra «En curso» "
               "es la última: sus días son los que lleva hasta hoy. El consumo por día es aproximado (lo comprado "
               "entre los días que duró)."],
    ))
    return pdf.salida()


def tabla_resumen(lista, hoy: date):
    """El resumen como Tabla de reportes (pantalla del centro de reportes y PDF)."""
    from apps.reportes.catalogo import Columna, Tabla

    vencidos = sum(1 for d in lista if d.estado == Estado.VENCIDO)
    pronto = sum(1 for d in lista if d.estado == Estado.PRONTO)
    return Tabla(
        columnas=[Columna("Código", peso=.8), Columna("Material", peso=2.2), Columna("Categoría", peso=1.2),
                  Columna("Compras", "entero", .7), Columna("Última compra", "fecha", .95), Columna("Días desde", "entero", .8),
                  Columna("Promedio (días)", "entero", .9), Columna("Más corta", "entero", .75), Columna("Más larga", "entero", .75),
                  Columna("Próximo pedido", "fecha", .95), Columna("Estado", peso=1.6)],
        filas=filas_resumen(lista), periodo=f"Al {hoy:%d/%m/%Y}", horizontal=True,
        vacio="Todavía no hay compras registradas. Regístrelas en Bodega › Compras y duración.",
        totales=["", f"{len(lista)} materiales", "", None, None, None, None, None, None, None,
                 f"{vencidos} vencidos · {pronto} pronto"],
        notas=["La duración de una compra va desde su fecha hasta el siguiente pedido del mismo material. "
               "El próximo pedido se estima sumando la duración promedio a la última compra."],
    )
