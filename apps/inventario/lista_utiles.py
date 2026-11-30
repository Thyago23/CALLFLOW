"""
«Lista y control de útiles» en el formato que la oficina ya usa (Lista de pedidos.xlsx).

Hoja «Lista de Útiles»:

    LISTA Y CONTROL DE ÚTILES – OFICINA, CAFETERÍA Y LIMPIEZA
    Fecha de control: dd/mm/aaaa    Responsable: …    Multivisas / T&T
    N° · Categoría · Útil / Producto · Unidad · Stock actual · Stock mínimo · Cantidad a comprar · Estado · Fecha · Responsable

«Cantidad a comprar» y «Estado» (OK / REABASTECER / AGOTADO) son fórmulas, igual que en el original,
y la hoja «Resumen» cuenta los productos por categoría.

Aquí se genera la lista (Excel y PDF) con el inventario actual y se lee la lista llenada (Excel o PDF)
para cargarla al sistema. Solo se leen Categoría, Útil / Producto, Unidad, Stock actual y Stock mínimo;
las demás columnas se calculan.
"""
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

from .models import Material

TITULO = "LISTA Y CONTROL DE ÚTILES – OFICINA, CAFETERÍA Y LIMPIEZA"
EMPRESA = "Multivisas / T&T"
HOJA_LISTA = "Lista de Útiles"
HOJA_RESUMEN = "Resumen"
ENCABEZADOS = ["N°", "Categoría", "Útil / Producto", "Unidad", "Stock actual", "Stock mínimo",
               "Cantidad a comprar", "Estado", "Fecha", "Responsable"]
FILA_ENCABEZADO = 5
FILAS_LIBRES = 30          # filas vacías con fórmulas para agregar productos nuevos
FILAS_MINIMAS = 100        # el original trae 100 filas (6 a 105)
MAX_FILAS = 2000

# Colores del original.
AZUL_OSCURO, AZUL = "1F4E78", "4472C4"
ROJO_SUAVE, AMARILLO_SUAVE, VERDE_SUAVE = "F4CCCC", "FFF2CC", "D9EAD3"

U = Material.Unidad
UNIDADES_LISTA = [U.UNIDAD, U.PAQUETE, U.CAJA, U.RESMA, U.FUNDA, U.GALON, U.ROLLO, U.PAR, U.LITRO, U.KILO]
_SINONIMOS_UNIDAD = {
    U.UNIDAD: ["unidad", "unidades", "u", "und", "unid", "un", "uds", "ud", "pieza", "piezas"],
    U.CAJA: ["caja", "cajas", "cj"],
    U.PAQUETE: ["paquete", "paquetes", "paq", "pqt", "pack"],
    U.RESMA: ["resma", "resmas"],
    U.FUNDA: ["funda", "fundas", "bolsa", "bolsas"],
    U.GALON: ["galon", "galones", "gl", "gal"],
    U.ROLLO: ["rollo", "rollos"],
    U.PAR: ["par", "pares"],
    U.LITRO: ["litro", "litros", "l", "lt", "lts"],
    U.KILO: ["kilo", "kilos", "kilogramo", "kilogramos", "kg"],
}
UNIDAD_POR_TEXTO = {s: codigo for codigo, sinonimos in _SINONIMOS_UNIDAD.items() for s in sinonimos}

# Encabezados que se leen (normalizados) -> campo.
_COLUMNAS = {
    "categoria": ["categoria"],
    "nombre": ["util producto", "producto", "util", "material", "articulo", "nombre", "descripcion", "item"],
    "unidad": ["unidad", "unidad de medida", "medida"],
    "stock_actual": ["stock actual", "stock", "existencia", "existencias", "cantidad actual"],
    "stock_minimo": ["stock minimo", "minimo"],
}


def normalizar(texto) -> str:
    """'Útil / Producto' -> 'util producto'."""
    texto = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", texto).split())


def unidad_de(texto) -> str | None:
    return UNIDAD_POR_TEXTO.get(normalizar(texto))


def etiqueta_unidad(codigo: str) -> str:
    return U(codigo).label if codigo in U.values else codigo


def estado_de(stock: Decimal, minimo: Decimal) -> str:
    """Misma regla que la fórmula del Excel."""
    if stock == 0:
        return "AGOTADO"
    return "REABASTECER" if stock <= minimo else "OK"


def _numero(valor: Decimal):
    """5 en vez de 5.00 en el Excel."""
    valor = Decimal(valor)
    return int(valor) if valor == valor.to_integral_value() else float(valor)


def _texto_numero(valor: Decimal) -> str:
    return f"{Decimal(valor).normalize():f}"


# =========================================================================== lectura
@dataclass
class Fila:
    fila: int                       # fila del Excel o línea del PDF, para los mensajes
    categoria: str = ""
    nombre: str = ""
    unidad: str = ""                # código (UNIDAD, CAJA…) o "" si no vino
    unidad_texto: str = ""          # lo que vino en el archivo
    stock_actual: Decimal | None = None
    stock_minimo: Decimal | None = None
    errores: list[str] = field(default_factory=list)

    def a_dict(self) -> dict:
        return {"fila": self.fila, "categoria": self.categoria, "nombre": self.nombre, "unidad": self.unidad,
                "unidad_texto": self.unidad_texto,
                "stock_actual": None if self.stock_actual is None else str(self.stock_actual),
                "stock_minimo": None if self.stock_minimo is None else str(self.stock_minimo),
                "errores": self.errores}

    @classmethod
    def de_dict(cls, d: dict) -> "Fila":
        return cls(fila=d["fila"], categoria=d["categoria"], nombre=d["nombre"], unidad=d["unidad"],
                   unidad_texto=d.get("unidad_texto", ""),
                   stock_actual=None if d["stock_actual"] is None else Decimal(d["stock_actual"]),
                   stock_minimo=None if d["stock_minimo"] is None else Decimal(d["stock_minimo"]),
                   errores=list(d.get("errores", [])))


@dataclass
class Lista:
    filas: list[Fila]
    fecha: date | None = None
    responsable: str = ""
    archivo: str = ""

    def a_dict(self) -> dict:
        return {"filas": [f.a_dict() for f in self.filas], "fecha": self.fecha.isoformat() if self.fecha else None,
                "responsable": self.responsable, "archivo": self.archivo}

    @classmethod
    def de_dict(cls, d: dict) -> "Lista":
        return cls(filas=[Fila.de_dict(f) for f in d["filas"]],
                   fecha=date.fromisoformat(d["fecha"]) if d.get("fecha") else None,
                   responsable=d.get("responsable", ""), archivo=d.get("archivo", ""))


def _limpiar(texto) -> str:
    return " ".join(str(texto or "").split())


def _cantidad(valor, fila: Fila, columna: str) -> Decimal | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, bool):
        valor = None
    try:
        if isinstance(valor, (int, float, Decimal)):
            numero = Decimal(str(valor))
        else:
            texto = str(valor).strip().replace(" ", "")
            if "," in texto and "." not in texto:
                texto = texto.replace(",", ".")       # 2,5 -> 2.5
            numero = Decimal(texto)
    except (InvalidOperation, TypeError):
        fila.errores.append(f"«{columna}» no es un número: {valor}.")
        return None
    if numero < 0:
        fila.errores.append(f"«{columna}» no puede ser negativo.")
        return None
    if numero != numero.quantize(Decimal("0.01")):
        fila.errores.append(f"«{columna}» admite hasta 2 decimales.")
        return None
    if numero >= Decimal("1e10"):
        fila.errores.append(f"«{columna}» es demasiado grande.")
        return None
    return numero


def _armar_fila(numero_fila: int, categoria, nombre, unidad, stock, minimo) -> Fila | None:
    fila = Fila(fila=numero_fila, categoria=_limpiar(categoria)[:80], nombre=_limpiar(nombre))
    if not fila.nombre:
        if any(_limpiar(v) for v in (categoria, unidad, stock, minimo) if not isinstance(v, (int, float, Decimal))) \
                or any(isinstance(v, (int, float, Decimal)) and v for v in (stock, minimo)):
            fila.errores.append("Falta el nombre del producto.")
            return fila
        return None  # fila vacía (o con solo las fórmulas)
    if len(fila.nombre) > 120:
        fila.errores.append("El nombre del producto supera los 120 caracteres.")
    fila.unidad_texto = _limpiar(unidad)
    if fila.unidad_texto:
        fila.unidad = unidad_de(fila.unidad_texto) or ""
        if not fila.unidad:
            validas = ", ".join(etiqueta_unidad(u) for u in UNIDADES_LISTA)
            fila.errores.append(f"Unidad «{fila.unidad_texto}» no reconocida (use {validas}).")
    fila.stock_actual = _cantidad(stock, fila, "Stock actual")
    fila.stock_minimo = _cantidad(minimo, fila, "Stock mínimo")
    return fila


def _marcar_repetidos(filas: list[Fila]) -> None:
    vistos: dict[str, int] = {}
    for f in filas:
        clave = normalizar(f.nombre)
        if not clave:
            continue
        if clave in vistos:
            f.errores.append(f"El producto está repetido (también en la fila {vistos[clave]}).")
        else:
            vistos[clave] = f.fila


def _fecha(valor) -> date | None:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", str(valor or ""))
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def leer_archivo(archivo) -> Lista:
    nombre = (getattr(archivo, "name", "") or "").lower()
    if nombre.endswith((".xlsx", ".xlsm")):
        lista = leer_excel(archivo)
    elif nombre.endswith(".pdf"):
        lista = leer_pdf(archivo)
    else:
        raise ValidationError("Suba la lista en Excel (.xlsx) o en PDF.")
    lista.archivo = getattr(archivo, "name", "") or ""
    if not lista.filas:
        raise ValidationError("El archivo no tiene productos: revise que tenga las columnas «Útil / Producto», "
                              "«Unidad», «Stock actual» y «Stock mínimo».")
    if len(lista.filas) > MAX_FILAS:
        raise ValidationError(f"El archivo tiene más de {MAX_FILAS} productos.")
    _marcar_repetidos(lista.filas)
    return lista


# --------------------------------------------------------------------------- Excel
def _columnas_de(fila_valores) -> dict[str, int]:
    columnas: dict[str, int] = {}
    for indice, valor in enumerate(fila_valores):
        texto = normalizar(valor)
        if not texto:
            continue
        for campo, sinonimos in _COLUMNAS.items():
            if campo not in columnas and texto in sinonimos:
                columnas[campo] = indice
                break
    return columnas if {"nombre", "stock_actual"} <= columnas.keys() else {}


def _valor_a_la_derecha(fila_valores, indice):
    for valor in fila_valores[indice + 1:indice + 4]:
        if valor not in (None, ""):
            return valor
    return None


def leer_excel(archivo) -> Lista:
    from openpyxl import load_workbook

    try:
        libro = load_workbook(io.BytesIO(archivo.read()), data_only=True, read_only=True)
    except Exception as error:  # archivo dañado, protegido o que no es un Excel
        raise ValidationError("No se pudo abrir el Excel. Verifique que sea un .xlsx válido y sin contraseña.") from error

    hojas = sorted(libro.worksheets, key=lambda h: normalizar(h.title) != normalizar(HOJA_LISTA))
    try:
        for hoja in hojas:
            fecha, responsable, columnas, filas = None, "", {}, []
            for numero, valores in enumerate(hoja.iter_rows(max_row=MAX_FILAS + 60, values_only=True), start=1):
                valores = list(valores)
                if not columnas:
                    for i, valor in enumerate(valores):
                        texto = normalizar(valor)
                        if texto.startswith("fecha de control"):
                            fecha = _fecha(_valor_a_la_derecha(valores, i)) or fecha
                        elif texto == "responsable" and numero < 30:
                            responsable = _limpiar(_valor_a_la_derecha(valores, i))[:120] or responsable
                    columnas = _columnas_de(valores) if numero <= 40 else {}
                    if not columnas and numero > 40:
                        break
                    continue

                def celda(campo):
                    i = columnas.get(campo)
                    return valores[i] if i is not None and i < len(valores) else None

                fila = _armar_fila(numero, celda("categoria"), celda("nombre"), celda("unidad"),
                                   celda("stock_actual"), celda("stock_minimo"))
                if fila:
                    filas.append(fila)
            if columnas:
                return Lista(filas=filas, fecha=fecha, responsable=responsable)
    finally:
        libro.close()
    raise ValidationError("No se encontró la tabla de útiles: el Excel debe tener los encabezados "
                          "«Útil / Producto» y «Stock actual», como la lista que se descarga del sistema.")


# --------------------------------------------------------------------------- PDF
FIN_PAGINA = "\f"
_NUMERO = r"\d{1,10}(?:[.,]\d{1,2})?"
_ESTADOS = ("OK", "REABASTECER", "AGOTADO")


def _separar_unidad(partes: list[str]) -> tuple[list[str], str, list[str]] | None:
    """[1, Oficina, Papel bond A4, Resma, 0, 5, …] -> (antes de la unidad, unidad, después)."""
    for i in range(len(partes) - 1, 0, -1):
        if unidad_de(partes[i]) and i + 1 < len(partes) and re.fullmatch(_NUMERO, partes[i + 1]):
            return partes[:i], partes[i], partes[i + 1:]
    return None


def _fila_pdf(linea: str, numero_linea: int, categorias: set[str]) -> Fila | None:
    """Una fila del PDF: «1  Oficina  Papel bond A4  Resma  0  5  5  AGOTADO  06/10/2026  Diego»."""
    linea = linea.strip()
    m = re.match(r"(\d{1,4})\s*(\S.*)", linea)  # Excel a veces pega el N° a la categoría: «1Oficina»
    if not m:
        return None
    columnas = [c.strip() for c in re.split(r"\s{2,}", m.group(2)) if c.strip()]
    separado = _separar_unidad(columnas)
    if not separado:  # el PDF juntó columnas con un solo espacio: probar palabra por palabra
        palabras = m.group(2).split()
        separado = _separar_unidad(palabras)
        if not separado:
            return None
        antes, unidad, despues = separado
        texto = " ".join(antes)
        categoria = next((c for c in sorted(categorias, key=len, reverse=True)
                          if normalizar(texto).startswith(normalizar(c) + " ")), "")
        nombre = texto[len(categoria):].strip() if categoria else texto
    else:
        antes, unidad, despues = separado
        if len(antes) >= 2:
            categoria, nombre = antes[0], " ".join(antes[1:])
        else:
            texto = antes[0] if antes else ""
            categoria = next((c for c in sorted(categorias, key=len, reverse=True)
                              if normalizar(texto).startswith(normalizar(c) + " ")), "")
            nombre = texto[len(categoria):].strip() if categoria else texto
        despues = " ".join(despues).split()
    numeros = []
    for parte in despues:
        if re.fullmatch(_NUMERO, parte) and len(numeros) < 2:
            numeros.append(parte)
        else:
            break
    stock = numeros[0] if numeros else None
    minimo = numeros[1] if len(numeros) > 1 else None
    return _armar_fila(numero_linea, categoria, nombre, unidad, stock, minimo)


def _columnas_pdf(encabezado: str) -> tuple[int, int, int] | None:
    """Dónde empiezan «Categoría», «Útil / Producto» y «Unidad» en la línea del encabezado."""
    categoria = encabezado.find("Categor")
    producto = encabezado.find("Útil") if "Útil" in encabezado else encabezado.find("Producto")
    unidad = encabezado.find("Unidad")
    return (categoria, producto, unidad) if -1 not in (categoria, producto, unidad) else None


def leer_pdf(archivo) -> Lista:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        lector = PdfReader(io.BytesIO(archivo.read()))
        if lector.is_encrypted:
            raise ValidationError("El PDF está protegido con contraseña.")
        lineas = []
        for pagina in lector.pages:
            lineas.extend((pagina.extract_text(extraction_mode="layout") or "").splitlines())
            lineas.append(FIN_PAGINA)
    except ValidationError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as error:
        raise ValidationError("No se pudo leer el PDF. Verifique que no esté dañado.") from error

    from .models import CategoriaMaterial  # para separar «Categoría» y «Producto» cuando el PDF las junta
    categorias = set(CategoriaMaterial.objects.values_list("nombre", flat=True)) | {"Oficina", "Cafetería", "Limpieza"}

    texto = "\n".join(lineas).replace(FIN_PAGINA, "")
    if not texto.strip():
        raise ValidationError("El PDF no tiene texto (parece una imagen escaneada). Suba el Excel o un PDF "
                              "exportado desde Excel o desde CALLFLOW.")
    # Al imprimir desde Excel la etiqueta puede salir cortada («Fecha de»).
    m_fecha = re.search(r"Fecha de(?:\s+control)?:?\s*(\d{1,2}/\d{1,2}/\d{4})", texto, re.IGNORECASE)
    m_resp = re.search(r"Responsable:?[ \t]*(\S.*?)(?:\s{2,}|$)", texto, re.IGNORECASE | re.MULTILINE)
    responsable = _limpiar(m_resp.group(1)) if m_resp else ""
    if normalizar(responsable) in {"multivisas t t", ""} or normalizar(responsable).startswith("multivisas"):
        responsable = ""

    filas, en_tabla, columnas, anterior_es_fila = [], False, None, False
    for numero, linea in enumerate(lineas, start=1):
        normal = normalizar(linea)
        if all(p in normal for p in ("producto", "unidad", "stock")):  # encabezado (se repite en cada página)
            en_tabla, anterior_es_fila = True, False
            columnas = _columnas_pdf(linea)
            continue
        if not en_tabla:
            continue
        fila = _fila_pdf(linea, numero, categorias)
        if fila:
            filas.append(fila)
            anterior_es_fila = True
        elif anterior_es_fila and columnas and linea.strip():
            # Celda con texto largo que Excel partió en dos líneas: «Fundas de basura grande y» / «pequeña».
            inicio, fin = len(linea) - len(linea.lstrip()), len(linea.rstrip())
            categoria, producto, unidad = columnas
            if categoria - 2 <= inicio and fin <= unidad + 1:
                continuacion = _limpiar(linea)
                if inicio < producto - 1:
                    filas[-1].categoria = f"{filas[-1].categoria} {continuacion}"[:80]
                else:
                    filas[-1].nombre = f"{filas[-1].nombre} {continuacion}"
                    if len(filas[-1].nombre) > 120 and not any("120" in e for e in filas[-1].errores):
                        filas[-1].errores.append("El nombre del producto supera los 120 caracteres.")
            else:
                anterior_es_fila = False
        else:
            anterior_es_fila = False
    if not en_tabla:
        raise ValidationError("No se encontró la tabla de útiles en el PDF: debe tener los encabezados "
                              "«Útil / Producto» y «Stock actual», como la lista que se descarga del sistema.")
    return Lista(filas=filas, fecha=_fecha(m_fecha.group(1)) if m_fecha else None, responsable=responsable[:120])


# =========================================================================== generación
def _filas_de(materiales) -> list[tuple]:
    return [(m.categoria.nombre, m.nombre, etiqueta_unidad(m.unidad_medida), m.stock_actual, m.stock_minimo)
            for m in materiales]


def generar_excel(materiales, *, fecha: date, responsable: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    filas = _filas_de(materiales)
    libro = Workbook()
    hoja = libro.active
    hoja.title = HOJA_LISTA

    fino = Side(style="thin", color="000000")
    borde = Border(left=fino, right=fino, top=fino, bottom=fino)
    blanco_negrita = Font(bold=True, color="FFFFFF", size=11)

    hoja.merge_cells("A1:J1")
    hoja["A1"] = TITULO
    hoja["A1"].font = Font(bold=True, size=16, color="FFFFFF")
    hoja["A1"].fill = PatternFill("solid", fgColor=AZUL_OSCURO)
    hoja["A1"].alignment = Alignment(horizontal="center", vertical="center")
    hoja.row_dimensions[1].height = 27.95

    hoja["A3"], hoja["B3"] = "Fecha de control:", fecha
    hoja["B3"].number_format = "dd/mm/yyyy"
    hoja["D3"], hoja["E3"], hoja["G3"] = "Responsable:", responsable, EMPRESA
    for celda in ("A3", "D3"):
        hoja[celda].font = Font(bold=True)

    for col, texto in enumerate(ENCABEZADOS, start=1):
        c = hoja.cell(FILA_ENCABEZADO, col, texto)
        c.font = blanco_negrita
        c.fill = PatternFill("solid", fgColor=AZUL)
        c.border = borde
        c.alignment = Alignment(vertical="center", wrap_text=True)
    hoja.row_dimensions[FILA_ENCABEZADO].height = 30

    primera = FILA_ENCABEZADO + 1
    ultima = primera + max(FILAS_MINIMAS, len(filas) + FILAS_LIBRES) - 1
    for r in range(primera, ultima + 1):
        dato = filas[r - primera] if r - primera < len(filas) else None
        if dato:
            categoria, nombre, unidad, stock, minimo = dato
            hoja.cell(r, 1, r - FILA_ENCABEZADO)
            hoja.cell(r, 2, categoria)
            hoja.cell(r, 3, nombre)
            hoja.cell(r, 4, unidad)
            hoja.cell(r, 5, _numero(stock))
            hoja.cell(r, 6, _numero(minimo))
        else:
            hoja.cell(r, 1, f'=IF(C{r}="","",ROW()-{FILA_ENCABEZADO})')
        hoja.cell(r, 7, f'=IF(C{r}="","",MAX(F{r}-E{r},0))')
        hoja.cell(r, 8, f'=IF(C{r}="","",IF(E{r}=0,"AGOTADO",IF(E{r}<=F{r},"REABASTECER","OK")))')
        hoja.cell(r, 9, f'=IF(C{r}="","",$B$3)').number_format = "dd/mm/yyyy"
        hoja.cell(r, 10, f'=IF(C{r}="","",$E$3)')
        for col in range(1, 11):
            hoja.cell(r, col).border = borde

    for letra, ancho in {"A": 7, "B": 16, "C": 34, "D": 14, "E": 13, "F": 13, "G": 18, "H": 17, "I": 14, "J": 24}.items():
        hoja.column_dimensions[letra].width = ancho
    hoja.freeze_panes = f"A{primera}"
    hoja.auto_filter.ref = f"A{FILA_ENCABEZADO}:J{ultima}"
    hoja.page_setup.orientation = "landscape"
    hoja.page_setup.fitToWidth, hoja.page_setup.fitToHeight = 1, 0
    hoja.sheet_properties.pageSetUpPr.fitToPage = True
    hoja.print_title_rows = f"{FILA_ENCABEZADO}:{FILA_ENCABEZADO}"

    rango_estado = f"H{primera}:H{ultima}"
    for valor, color in (("AGOTADO", ROJO_SUAVE), ("REABASTECER", AMARILLO_SUAVE), ("OK", VERDE_SUAVE)):
        hoja.conditional_formatting.add(rango_estado, FormulaRule(
            formula=[f'H{primera}="{valor}"'], fill=PatternFill("solid", fgColor=color, bgColor=color)))

    # Listas desplegables (en una hoja oculta: las categorías pueden ser muchas).
    from .models import CategoriaMaterial
    categorias = sorted({c for c, *_ in filas} | set(CategoriaMaterial.objects.values_list("nombre", flat=True)))
    listas = libro.create_sheet("Listas")
    listas.sheet_state = "hidden"
    for i, nombre in enumerate(categorias, start=1):
        listas.cell(i, 1, nombre)
    for i, codigo in enumerate(UNIDADES_LISTA, start=1):
        listas.cell(i, 2, etiqueta_unidad(codigo))
    v_categoria = DataValidation(type="list", formula1=f"=Listas!$A$1:$A${max(len(categorias), 1)}", allow_blank=True,
                                 errorStyle="warning", error="La categoría no existe: se creará al cargar la lista.",
                                 showErrorMessage=True)
    v_unidad = DataValidation(type="list", formula1=f"=Listas!$B$1:$B${len(UNIDADES_LISTA)}", allow_blank=True,
                              error="Elija una unidad de la lista.", showErrorMessage=True)
    for v, col in ((v_categoria, "B"), (v_unidad, "D")):
        hoja.add_data_validation(v)
        v.add(f"{col}{primera}:{col}{ultima}")

    # Hoja «Resumen», como en el original.
    resumen = libro.create_sheet(HOJA_RESUMEN, 1)
    resumen.merge_cells("A1:D1")
    resumen["A1"] = "RESUMEN DE ABASTECIMIENTO"
    resumen["A1"].font = Font(bold=True, size=16, color="FFFFFF")
    resumen["A1"].fill = PatternFill("solid", fgColor=AZUL_OSCURO)
    resumen.row_dimensions[1].height = 21
    for col, texto in enumerate(["Categoría", "Total productos", "Por reabastecer", "Agotados"], start=1):
        c = resumen.cell(3, col, texto)
        c.font = blanco_negrita
        c.fill = PatternFill("solid", fgColor=AZUL)
    rango_b, rango_h = f"'{HOJA_LISTA}'!B{primera}:B{ultima}", f"'{HOJA_LISTA}'!H{primera}:H{ultima}"
    categorias_resumen = list(dict.fromkeys(c for c, *_ in filas)) or ["Oficina", "Cafetería", "Limpieza"]
    for r, nombre in enumerate(categorias_resumen, start=4):
        resumen.cell(r, 1, nombre)
        resumen.cell(r, 2, f"=COUNTIF({rango_b},A{r})")
        resumen.cell(r, 3, f'=COUNTIFS({rango_b},A{r},{rango_h},"REABASTECER")')
        resumen.cell(r, 4, f'=COUNTIFS({rango_b},A{r},{rango_h},"AGOTADO")')
    r = 4 + len(categorias_resumen) + 2
    instrucciones = [
        "Cómo usar:",
        f"1. Coloca la fecha y el responsable en la hoja '{HOJA_LISTA}'.",
        "2. Actualiza el stock actual de cada producto.",
        "3. El sistema calcula automáticamente la cantidad a comprar.",
        "4. El estado cambia automáticamente a OK, REABASTECER o AGOTADO.",
        "5. Puedes agregar nuevos productos en las filas disponibles.",
        "6. Sube este archivo en CALLFLOW › Inventario › Cargar lista para actualizar el stock.",
    ]
    for i, texto in enumerate(instrucciones):
        resumen.cell(r + i, 1, texto).font = Font(bold=(i == 0))
    for letra, ancho in {"A": 75, "B": 18, "C": 16, "D": 15}.items():
        resumen.column_dimensions[letra].width = ancho

    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


def generar_pdf(materiales, *, fecha: date, responsable: str) -> bytes:
    from fpdf import FPDF

    from apps.documentos.contratos import _latin1

    filas = _filas_de(materiales)
    pdf = FPDF(orientation="L", format="A4")
    pdf.set_title(_latin1("Lista y control de útiles"))
    pdf.set_creator("CALLFLOW")
    pdf.set_margins(10, 10, 10)
    pdf.set_auto_page_break(True, 12)
    pdf.alias_nb_pages()
    ancho_total = pdf.w - pdf.l_margin - pdf.r_margin
    anchos = [10, 28, 72, 20, 22, 22, 26, 27, 22]
    anchos.append(ancho_total - sum(anchos))
    alineacion = ["C", "L", "L", "L", "R", "R", "R", "C", "C", "L"]
    colores_estado = {"AGOTADO": (0xF4, 0xCC, 0xCC), "REABASTECER": (0xFF, 0xF2, 0xCC), "OK": (0xD9, 0xEA, 0xD3)}

    def celda(texto, ancho, alto, align="L", relleno=False, negrita=False):
        texto = _latin1(str(texto))
        tam = 8.5
        pdf.set_font("Helvetica", "B" if negrita else "", tam)
        while pdf.get_string_width(texto) > ancho - 2 and tam > 5:  # achica la letra en vez de cortar el nombre
            tam -= 0.5
            pdf.set_font("Helvetica", "B" if negrita else "", tam)
        pdf.cell(ancho, alto, texto, border=1, align=align, fill=relleno)

    def encabezado_tabla():
        pdf.set_fill_color(0x44, 0x72, 0xC4)
        pdf.set_text_color(255, 255, 255)
        for texto, ancho in zip(ENCABEZADOS, anchos):
            celda(texto, ancho, 8, "C", relleno=True, negrita=True)
        pdf.ln()
        pdf.set_text_color(0, 0, 0)

    pdf.add_page()
    pdf.set_fill_color(0x1F, 0x4E, 0x78)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(ancho_total, 10, _latin1(TITULO), align="C", fill=True)
    pdf.ln(13)
    pdf.set_text_color(0, 0, 0)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(32, 6, "Fecha de control:")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(40, 6, f"{fecha:%d/%m/%Y}")
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(25, 6, "Responsable:")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(90, 6, _latin1(responsable))
    pdf.cell(0, 6, _latin1(EMPRESA), align="R")
    pdf.ln(9)

    encabezado_tabla()
    for n, (categoria, nombre, unidad, stock, minimo) in enumerate(filas, start=1):
        if pdf.will_page_break(7):
            pdf.add_page()
            encabezado_tabla()
        estado = estado_de(stock, minimo)
        valores = [n, categoria, nombre, unidad, _texto_numero(stock), _texto_numero(minimo),
                   _texto_numero(max(minimo - stock, Decimal(0))), estado, f"{fecha:%d/%m/%Y}", responsable]
        for i, (valor, ancho) in enumerate(zip(valores, anchos)):
            relleno = i == 7
            if relleno:
                pdf.set_fill_color(*colores_estado[estado])
            celda(valor, ancho, 7, alineacion[i], relleno=relleno)
        pdf.ln()
    if not filas:
        pdf.set_font("Helvetica", "I", 9)
        pdf.cell(ancho_total, 8, _latin1("No hay materiales registrados."), border=1, align="C")
    return bytes(pdf.output())


def nombre_archivo(fecha: date, extension: str) -> str:
    return f"Lista de utiles {fecha:%Y-%m-%d}.{extension}"
