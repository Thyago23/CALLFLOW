"""
Descarga del libro diario y del libro mayor en Excel, con el formato de las hojas «Libro diario» y «Libro mayor»
de «NUEVO REGISTRO MULTIVISAS.xlsx» y los colores del logo de Multivisas (azul marino y magenta).
"""
from datetime import date
from io import BytesIO

# Colores del logo (static/img/logo-multivisa.png).
MARINO = "002352"
MAGENTA = "E6007E"
MARINO_SUAVE = "E6EAF0"
FRANJA = "F3F5F9"
LINEA = "B4BFCF"
DINERO = '#,##0.00;-#,##0.00;"-"'
ENCABEZADOS_MAYOR = ("Fecha", "N.º asiento", "Detalle / concepto", "Debe", "Haber", "Saldo")
ENCABEZADOS_DIARIO = ("Fecha", "N.º asiento", "Nombre de la cuenta", "Detalle / concepto de la operación",
                      "N.º de comprobante", "Debe ($)", "Haber ($)", "Observaciones")


def texto_periodo(desde: date | None, hasta: date | None) -> str:
    if desde and hasta:
        if (desde.month, desde.day, hasta.month, hasta.day) == (1, 1, 12, 31) and desde.year == hasta.year:
            return str(desde.year)
        return f"del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}"
    if desde:
        return f"desde el {desde:%d/%m/%Y}"
    if hasta:
        return f"hasta el {hasta:%d/%m/%Y}"
    return "todos los asientos contabilizados"


def _detalle(linea) -> str:
    detalle = linea.detalle or linea.asiento.concepto
    return f"{detalle} · {linea.tercero_visible}" if linea.tercero_visible else detalle


def _titulo(hoja, empresa, libro: str, periodo: str, columnas: int):
    """Filas 1 a 3: la empresa en una banda marino, el nombre del libro en magenta y el período."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    hoja.merge_cells(start_row=1, start_column=1, end_row=1, end_column=columnas)
    celda = hoja.cell(1, 1, empresa.nombre.upper())
    celda.font = Font(bold=True, size=14, color="FFFFFF")
    celda.fill = PatternFill("solid", fgColor=MARINO)
    celda.alignment = Alignment(horizontal="center", vertical="center")
    hoja.row_dimensions[1].height = 24
    hoja.merge_cells(start_row=2, start_column=1, end_row=2, end_column=columnas)
    celda = hoja.cell(2, 1, libro)
    celda.font = Font(bold=True, size=13, color=MAGENTA)
    celda.alignment = Alignment(horizontal="center")
    for col in range(1, columnas + 1):
        hoja.cell(2, col).border = Border(bottom=Side(style="medium", color=MAGENTA))
    hoja.cell(3, 1, f"Período: {periodo}").font = Font(italic=True, color=MARINO)


def _encabezado(hoja, fila: int, textos):
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    fino = Side(style="thin", color=LINEA)
    for col, texto in enumerate(textos, start=1):
        celda = hoja.cell(fila, col, texto)
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor=MARINO)
        celda.border = Border(left=fino, right=fino, top=fino, bottom=Side(style="medium", color=MAGENTA))
        celda.alignment = Alignment(vertical="center", wrap_text=True)


def _fila_total(hoja, fila: int, columnas: int, columnas_dinero):
    from openpyxl.styles import Border, Font, PatternFill, Side

    fino = Side(style="thin", color=LINEA)
    for col in range(1, columnas + 1):
        celda = hoja.cell(fila, col)
        celda.font = Font(bold=True, color=MARINO)
        celda.fill = PatternFill("solid", fgColor=MARINO_SUAVE)
        celda.border = Border(left=fino, right=fino, bottom=fino, top=Side(style="medium", color=MARINO))
        if col in columnas_dinero:
            celda.number_format = DINERO


def _guardar(libro, hoja, anchos: dict, horizontal: bool = False) -> bytes:
    for letra, ancho in anchos.items():
        hoja.column_dimensions[letra].width = ancho
    if horizontal:
        hoja.page_setup.orientation = "landscape"
    hoja.page_setup.fitToWidth, hoja.page_setup.fitToHeight = 1, 0
    hoja.sheet_properties.pageSetUpPr.fitToPage = True
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()


# --------------------------------------------------------------------------- libro diario
def generar_diario(empresa, diario, *, desde: date | None, hasta: date | None) -> bytes:
    """Hoja «Libro diario»: una fila por línea de asiento y «TOTALES DEL PERÍODO» con CUADRADO / REVISAR DIFERENCIA."""
    from openpyxl import Workbook
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Libro diario"
    fino = Side(style="thin", color=LINEA)
    _titulo(hoja, empresa, "LIBRO DIARIO", texto_periodo(desde, hasta), columnas=8)
    encabezado = 5
    _encabezado(hoja, encabezado, ENCABEZADOS_DIARIO)
    hoja.row_dimensions[encabezado].height = 30

    r = encabezado + 1
    for i, (asiento, lineas) in enumerate(diario.asientos):
        franja = PatternFill("solid", fgColor=FRANJA) if i % 2 else None
        for j, linea in enumerate(lineas):
            valores = (asiento.fecha, asiento.numero, f"{linea.cuenta.codigo} {linea.cuenta.nombre}", _detalle(linea),
                       asiento.documento or None, linea.debe or None, linea.haber or None, asiento.observaciones or None)
            # La primera línea de cada asiento lleva una raya magenta arriba: separa un asiento del otro.
            arriba = Side(style="thin", color=MAGENTA) if j == 0 else fino
            for col, valor in enumerate(valores, start=1):
                celda = hoja.cell(r, col, valor)
                celda.border = Border(left=fino, right=fino, bottom=fino, top=arriba)
                if franja:
                    celda.fill = franja
                if col == 1:
                    celda.number_format = "dd/mm/yyyy"
                elif col == 2:
                    celda.font = Font(bold=True, color=MAGENTA)
                    celda.alignment = Alignment(horizontal="center")
                elif col == 3 and linea.haber:
                    celda.alignment = Alignment(indent=2)  # como en el libro escrito a mano: el haber va sangrado
                elif col in (6, 7):
                    celda.number_format = DINERO
            r += 1
    if not diario.asientos:
        hoja.cell(r, 1, "No hay asientos contabilizados en el período.").font = Font(italic=True)
        r += 1

    primera, ultima = encabezado + 1, r - 1
    hoja.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
    hoja.cell(r, 1, "TOTALES DEL PERÍODO")
    hoja.cell(r, 6, f"=SUM(F{primera}:F{ultima})")
    hoja.cell(r, 7, f"=SUM(G{primera}:G{ultima})")
    hoja.cell(r, 8, f'=IF(ROUND(F{r}-G{r},2)=0,"CUADRADO","REVISAR DIFERENCIA")')
    _fila_total(hoja, r, 8, (6, 7))
    for texto, color in (("CUADRADO", MARINO), ("REVISAR DIFERENCIA", MAGENTA)):
        hoja.conditional_formatting.add(f"H{r}", CellIsRule(
            operator="equal", formula=[f'"{texto}"'], font=Font(bold=True, color="FFFFFF"),
            fill=PatternFill("solid", fgColor=color, bgColor=color)))

    hoja.freeze_panes = f"A{encabezado + 1}"
    hoja.print_title_rows = f"{encabezado}:{encabezado}"
    return _guardar(libro, hoja, {"A": 12, "B": 11, "C": 36, "D": 44, "E": 18, "F": 14, "G": 14, "H": 24},
                    horizontal=True)


# --------------------------------------------------------------------------- libro mayor
def generar_mayor(empresa, tarjetas, *, desde: date | None, hasta: date | None) -> bytes:
    """Hoja «Libro mayor»: por cuenta, «Código / Nombre / Período», sus movimientos con saldo y la fila Total."""
    from openpyxl import Workbook
    from openpyxl.styles import Border, Font, Side

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Libro mayor"
    fino = Side(style="thin", color=LINEA)
    borde = Border(left=fino, right=fino, top=fino, bottom=fino)
    periodo = texto_periodo(desde, hasta)
    _titulo(hoja, empresa, "LIBRO MAYOR", periodo, columnas=6)

    r = 5
    if not tarjetas:
        hoja.cell(r, 1, "No hay asientos contabilizados en el período.").font = Font(italic=True)
    for t in tarjetas:
        hoja.cell(r, 1, "Código de cuenta:").font = Font(bold=True, color=MARINO)
        hoja.cell(r, 2, t.cuenta.codigo).font = Font(bold=True, color=MAGENTA)
        hoja.cell(r, 3, "Nombre de la cuenta:").font = Font(bold=True, color=MARINO)
        hoja.cell(r, 4, t.cuenta.nombre.upper()).font = Font(bold=True, color=MAGENTA)
        hoja.cell(r + 1, 1, "Período:").font = Font(bold=True, color=MARINO)
        hoja.cell(r + 1, 2, periodo)
        hoja.cell(r + 1, 3, f"Naturaleza {t.cuenta.get_naturaleza_display().lower()}").font = Font(italic=True, color="595959")
        r += 2
        _encabezado(hoja, r, ENCABEZADOS_MAYOR)
        r += 1
        primera = r
        if desde:
            hoja.cell(r, 1, desde).number_format = "dd/mm/yyyy"
            hoja.cell(r, 3, "Saldo anterior").font = Font(italic=True)
            hoja.cell(r, 6, t.anterior).number_format = DINERO
            for col in range(1, 7):
                hoja.cell(r, col).border = borde
            r += 1
        for linea, saldo in t.filas:
            hoja.cell(r, 1, linea.asiento.fecha).number_format = "dd/mm/yyyy"
            hoja.cell(r, 2, linea.asiento.numero).font = Font(bold=True, color=MAGENTA)
            hoja.cell(r, 3, _detalle(linea))
            if linea.debe:
                hoja.cell(r, 4, linea.debe)
            if linea.haber:
                hoja.cell(r, 5, linea.haber)
            hoja.cell(r, 6, saldo)
            for col in range(1, 7):
                hoja.cell(r, col).border = borde
                if col >= 4:
                    hoja.cell(r, col).number_format = DINERO
            r += 1
        ultima = r - 1
        hoja.cell(r, 1, "Total")
        hoja.cell(r, 4, f"=SUM(D{primera}:D{ultima})" if ultima >= primera else 0)
        hoja.cell(r, 5, f"=SUM(E{primera}:E{ultima})" if ultima >= primera else 0)
        hoja.cell(r, 6, t.final)
        _fila_total(hoja, r, 6, (4, 5, 6))
        r += 3

    return _guardar(libro, hoja, {"A": 18, "B": 13, "C": 46, "D": 14, "E": 14, "F": 15})


# --------------------------------------------------------------------------- plantilla del balance inicial
ENCABEZADOS_BALANCE_INICIAL = ("Fecha corte", "Código cuenta", "Cuenta", "Debe", "Haber", "Documento soporte",
                               "Observaciones")


def plantilla_balance_inicial(empresa, cuentas, fecha: date) -> bytes:
    """Hoja «SALDOS_INICIALES» con todas las cuentas de movimiento: se llena el debe o el haber y se sube."""
    from openpyxl import Workbook
    from openpyxl.styles import Border, Font, Side

    libro = Workbook()
    hoja = libro.active
    hoja.title = "SALDOS_INICIALES"
    fino = Side(style="thin", color=LINEA)
    borde = Border(left=fino, right=fino, top=fino, bottom=fino)
    _titulo(hoja, empresa, "BALANCE INICIAL (SALDOS INICIALES)", f"saldos al {fecha:%d/%m/%Y}", columnas=7)
    hoja.cell(4, 1, "Activo al debe; pasivo y patrimonio al haber. El debe tiene que ser igual al haber. "
                    "Las filas en cero no se importan.").font = Font(italic=True, color="595959")
    encabezado = 5
    _encabezado(hoja, encabezado, ENCABEZADOS_BALANCE_INICIAL)
    r = encabezado + 1
    for cuenta in cuentas:
        for col, valor in enumerate((fecha, cuenta.codigo, cuenta.nombre, None, None, None, None), start=1):
            celda = hoja.cell(r, col, valor)
            celda.border = borde
            if col == 1:
                celda.number_format = "dd/mm/yyyy"
            elif col in (4, 5):
                celda.number_format = DINERO
        r += 1
    hoja.cell(r, 3, "TOTAL")
    hoja.cell(r, 4, f"=SUM(D{encabezado + 1}:D{r - 1})")
    hoja.cell(r, 5, f"=SUM(E{encabezado + 1}:E{r - 1})")
    _fila_total(hoja, r, 7, (4, 5))
    hoja.freeze_panes = f"A{encabezado + 1}"
    return _guardar(libro, hoja, {"A": 12, "B": 14, "C": 44, "D": 14, "E": 14, "F": 22, "G": 30})
