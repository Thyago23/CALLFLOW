"""
Balance inicial desde Excel: lee la hoja «SALDOS_INICIALES» (o cualquier hoja con columnas Código / Debe / Haber)
y la convierte en las líneas del asiento de apertura. No graba nada: la contadora revisa las líneas en el formulario
del asiento, elige las cuentas que no se encontraron y recién entonces guarda o contabiliza.
"""
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

from .models import CERO, CuentaContable

MAX_LINEAS = 200  # el formulario del asiento admite hasta 200 líneas
MAX_BYTES = 5 * 1024 * 1024
EXTENSIONES = (".xlsx", ".xlsm")


@dataclass
class BalanceLeido:
    fecha: date | None = None
    lineas: list[dict] = field(default_factory=list)  # {"cuenta": pk | None, "detalle", "debe", "haber"}
    avisos: list[str] = field(default_factory=list)
    hoja: str = ""

    @property
    def debe(self) -> Decimal:
        return sum((l["debe"] or CERO for l in self.lineas), CERO)

    @property
    def haber(self) -> Decimal:
        return sum((l["haber"] or CERO for l in self.lineas), CERO)


def _normal(texto) -> str:
    texto = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return " ".join(texto.lower().replace(".", " ").replace("º", " ").split())


def _codigo(valor) -> str:
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return str(valor).strip().strip(".").replace(" ", "")


def _dinero(valor) -> Decimal:
    """12.5, «12,50», «$ 1.234,56», «1,234.56», «-», vacío… → Decimal con dos decimales."""
    if valor is None or isinstance(valor, bool):
        return CERO
    if isinstance(valor, (int, float, Decimal)):
        return Decimal(str(valor)).quantize(Decimal("0.01"))
    texto = str(valor).strip().replace("$", "").replace(" ", "")
    if texto in ("", "-", "—"):
        return CERO
    negativo = texto.startswith("(") and texto.endswith(")")
    texto = texto.strip("()")
    if "," in texto and "." in texto:
        decimal = "," if texto.rfind(",") > texto.rfind(".") else "."
        texto = texto.replace("." if decimal == "," else ",", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        numero = Decimal(texto).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(valor) from None
    return -numero if negativo else numero


def _columnas(fila) -> dict[str, int] | None:
    """Ubica las columnas por su encabezado. Hace falta el código (o el nombre de la cuenta), el debe y el haber."""
    cols = {}
    for i, celda in enumerate(fila):
        t = _normal(celda)
        if not t:
            continue
        if "codigo" in t:
            cols.setdefault("codigo", i)
        elif t.startswith("fecha"):
            cols.setdefault("fecha", i)
        elif t.startswith("debe") or t == "debito":
            cols.setdefault("debe", i)
        elif t.startswith("haber") or t == "credito":
            cols.setdefault("haber", i)
        elif "cuenta" in t or t == "nombre":
            cols.setdefault("cuenta", i)
        elif "soporte" in t or "documento" in t:
            cols.setdefault("soporte", i)
        elif "observ" in t or "detalle" in t:
            cols.setdefault("observaciones", i)
    if "debe" in cols and "haber" in cols and ("codigo" in cols or "cuenta" in cols):
        return cols
    return None


def _elegir_hoja(libro):
    """La hoja de saldos iniciales si existe; si no, la primera que tenga los encabezados."""
    def prioridad(hoja):
        t = _normal(hoja.title).replace("_", " ")
        return 0 if "saldos iniciales" in t else 1 if any(p in t for p in ("balance", "apertura", "saldo")) else 2

    for hoja in sorted(libro.worksheets, key=prioridad):
        for n, fila in enumerate(hoja.iter_rows(min_row=1, max_row=20, values_only=True), start=1):
            cols = _columnas(fila)
            if cols:
                return hoja, n, cols
    raise ValidationError("No se encontró una hoja con las columnas «Código cuenta», «Debe» y «Haber».")


def leer(archivo) -> BalanceLeido:
    nombre = (getattr(archivo, "name", "") or "").lower()
    if not nombre.endswith(EXTENSIONES):
        raise ValidationError("Suba el archivo en formato Excel (.xlsx).")
    if getattr(archivo, "size", 0) > MAX_BYTES:
        raise ValidationError("El archivo pesa más de 5 MB.")
    from openpyxl import load_workbook
    try:
        libro = load_workbook(archivo, data_only=True, read_only=True)
    except Exception as error:  # archivo dañado, protegido o que no es Excel
        raise ValidationError("No se pudo abrir el Excel. Revise que no esté dañado ni protegido con clave.") from error
    try:
        hoja, encabezado, cols = _elegir_hoja(libro)
        filas = list(hoja.iter_rows(min_row=encabezado + 1, values_only=True))
    finally:
        libro.close()
    return _convertir(filas, cols, encabezado, hoja.title)


def _convertir(filas, cols, encabezado: int, titulo: str) -> BalanceLeido:
    from . import servicios

    resultado = BalanceLeido(hoja=titulo)
    hojas = {c.codigo: c for c in servicios.cuentas_de_movimiento()}
    por_nombre: dict[str, list[CuentaContable]] = {}
    for c in hojas.values():
        por_nombre.setdefault(_normal(c.nombre), []).append(c)
    grupos = set(CuentaContable.objects.values_list("codigo", flat=True)) - set(hojas)
    fechas, sin_valor = [], 0

    def celda(fila, clave):
        i = cols.get(clave)
        return fila[i] if i is not None and i < len(fila) else None

    for n, fila in enumerate(filas, start=encabezado + 1):
        codigo, nombre = _codigo(celda(fila, "codigo")), str(celda(fila, "cuenta") or "").strip()
        crudo_debe, crudo_haber = celda(fila, "debe"), celda(fila, "haber")
        if not codigo and not nombre and crudo_debe in (None, "") and crudo_haber in (None, ""):
            continue
        if _normal(codigo).startswith("total") or _normal(nombre).startswith("total"):
            continue
        try:
            debe, haber = _dinero(crudo_debe), _dinero(crudo_haber)
        except ValueError as error:
            resultado.avisos.append(f"Fila {n}: el valor «{error.args[0]}» no es un número; la fila no se tomó.")
            continue
        neto = debe - haber
        if not neto:
            sin_valor += 1
            continue
        if debe and haber:
            resultado.avisos.append(f"Fila {n} ({codigo} {nombre}): tenía debe y haber; se dejó la diferencia.")

        fecha = celda(fila, "fecha")
        if isinstance(fecha, datetime):
            fechas.append(fecha.date())
        elif isinstance(fecha, date):
            fechas.append(fecha)

        cuenta = hojas.get(codigo)
        if cuenta is None and nombre:
            candidatas = por_nombre.get(_normal(nombre), [])
            if len(candidatas) == 1:
                cuenta = candidatas[0]
                if codigo:
                    resultado.avisos.append(f"Fila {n}: el código {codigo} no está en el plan; se tomó «{cuenta}» por el nombre.")
        etiqueta = " ".join(p for p in (codigo, nombre) if p)
        if cuenta is None:
            motivo = (f"{codigo} es una cuenta de grupo, elija la subcuenta" if codigo in grupos
                      else "no está en el plan de cuentas, elíjala")
            resultado.avisos.append(f"Fila {n} «{etiqueta}»: {motivo} en la línea marcada.")

        partes = [str(celda(fila, k) or "").strip() for k in ("soporte", "observaciones")]
        detalle = " · ".join(p for p in partes if p)
        if cuenta is None:
            detalle = f"Excel: {etiqueta}" + (f" · {detalle}" if detalle else "")
        resultado.lineas.append({"cuenta": cuenta.pk if cuenta else None, "detalle": detalle[:255],
                                 "debe": neto if neto > 0 else None, "haber": -neto if neto < 0 else None})

    if not resultado.lineas:
        raise ValidationError("El Excel no tiene saldos: todas las filas están vacías o en cero.")
    if fechas:
        resultado.fecha = max(fechas)
        if len(set(fechas)) > 1:
            resultado.avisos.append(f"El Excel tiene varias fechas de corte; se tomó la última ({resultado.fecha:%d/%m/%Y}).")
    if sin_valor:
        resultado.avisos.append(f"Se omitieron {sin_valor} filas en cero.")

    debe, haber = resultado.debe, resultado.haber
    if debe != haber:
        diferencia = debe - haber
        lado = "haber" if diferencia > 0 else "debe"
        resultado.lineas.append({"cuenta": None, "debe": -diferencia if diferencia < 0 else None,
                                 "haber": diferencia if diferencia > 0 else None,
                                 "detalle": "Diferencia para cuadrar el balance inicial"})
        resultado.avisos.append(
            f"En el Excel el debe suma ${debe:,.2f} y el haber ${haber:,.2f}: se agregó una línea de "
            f"${abs(diferencia):,.2f} al {lado}. Elija su cuenta (normalmente Capital o Resultados acumulados).")
    if len(resultado.lineas) > MAX_LINEAS:
        raise ValidationError(f"El Excel tiene {len(resultado.lineas)} líneas con saldo; el asiento admite hasta {MAX_LINEAS}.")
    return resultado
