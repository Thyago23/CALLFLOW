"""
Inventario de suministros (SCRUM-25 a SCRUM-27).

El stock lo calcula la base de datos con cada movimiento (trigger inventario_aplicar_movimiento):
aquí solo se valida antes para dar mensajes claros. La base sigue siendo la última barrera:
rechaza salidas mayores al stock, materiales inactivos y la edición de movimientos.
"""
import re
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from .models import CategoriaMaterial, CompraSuministro, Material, MovimientoInventario

Tipo = MovimientoInventario.Tipo
TIPOS_QUE_SUMAN = {Tipo.ENTRADA, Tipo.AJUSTE_POSITIVO}
TIPOS_CON_MOTIVO = {Tipo.AJUSTE_POSITIVO, Tipo.AJUSTE_NEGATIVO}


def materiales_stock_bajo():
    return Material.objects.filter(activo=True, stock_actual__lte=F("stock_minimo"))


def resumen_bodega() -> dict:
    """Indicadores de la cabecera de la bodega."""
    activos = Material.objects.filter(activo=True)
    semana = MovimientoInventario.objects.filter(fecha__gte=timezone.now() - timedelta(days=7)).aggregate(
        entradas=Count("pk", filter=Q(tipo__in=TIPOS_QUE_SUMAN)),
        salidas=Count("pk", filter=~Q(tipo__in=TIPOS_QUE_SUMAN)),
    )
    return {
        "activos": activos.count(),
        "bajos": materiales_stock_bajo().count(),
        "agotados": activos.filter(stock_actual__lte=0).count(),
        "entradas_semana": semana["entradas"],
        "salidas_semana": semana["salidas"],
        "movimientos_semana": semana["entradas"] + semana["salidas"],
    }


def siguiente_codigo() -> str:
    """MAT-0001, MAT-0002… (el bloqueo evita que dos personas reciban el mismo código)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('codigo_material'))")
    numeros = [int(m.group(1)) for c in Material.todos.filter(codigo__startswith="MAT-").values_list("codigo", flat=True)
               if (m := re.fullmatch(r"MAT-(\d+)", c))]
    return f"MAT-{max(numeros, default=0) + 1:04d}"


def categoria_por_nombre(nombre: str) -> CategoriaMaterial:
    nombre = " ".join((nombre or "").split())
    existente = CategoriaMaterial.objects.filter(nombre__iexact=nombre).first()
    return existente or CategoriaMaterial.objects.create(nombre=nombre[:80])


def _mensaje_base_de_datos(error: DatabaseError) -> str:
    """El texto del RAISE EXCEPTION del trigger, sin el contexto técnico."""
    return str(error).strip().splitlines()[0]


@transaction.atomic
def crear_material(material: Material, stock_inicial: Decimal | None, usuario=None) -> Material:
    if not material.codigo:
        material.codigo = siguiente_codigo()
    material.save()
    if stock_inicial:
        registrar_movimiento(material, Tipo.ENTRADA, stock_inicial, "Stock inicial", usuario)
        material.refresh_from_db()
    return material


@transaction.atomic
def registrar_movimiento(material: Material, tipo: str, cantidad: Decimal, motivo: str = "", usuario=None) -> MovimientoInventario:
    """Registra una entrada, salida o ajuste y actualiza el stock. Los ajustes exigen motivo."""
    motivo = (motivo or "").strip()
    if tipo not in Tipo.values:
        raise ValidationError("Tipo de movimiento no válido.")
    if cantidad is None or cantidad <= 0:
        raise ValidationError("La cantidad debe ser mayor que cero.")
    if tipo in TIPOS_CON_MOTIVO and not motivo:
        raise ValidationError("Los ajustes deben indicar el motivo (ej.: conteo físico, material dañado).")

    actual = Material.objects.select_for_update().get(pk=material.pk)
    if not actual.activo:
        raise ValidationError(f"El material «{actual.nombre}» está inactivo y no admite movimientos.")
    if tipo not in TIPOS_QUE_SUMAN and cantidad > actual.stock_actual:
        raise ValidationError(
            f"Stock insuficiente de «{actual.nombre}»: hay {actual.stock_actual.normalize():f} "
            f"{actual.get_unidad_medida_display().lower()} y se quieren sacar {cantidad.normalize():f}."
        )
    try:
        with transaction.atomic():
            movimiento = MovimientoInventario.objects.create(
                material=actual, tipo=tipo, cantidad=cantidad, motivo=motivo[:255], responsable=usuario
            )
    except DatabaseError as error:  # la base rechazó el movimiento (otra persona sacó stock a la vez, etc.)
        raise ValidationError(_mensaje_base_de_datos(error)) from error
    movimiento.refresh_from_db()  # stock_resultante lo calcula el trigger
    material.refresh_from_db()
    return movimiento


# --------------------------------------------------------------------------- planilla editable (como el Excel)
MOTIVO_PLANILLA = "Conteo físico · corrección en la planilla"


def _nombre_libre(nombre: str, excluir=None) -> str:
    nombre = " ".join((nombre or "").split())
    if not nombre:
        raise ValidationError({"nombre": "Escriba el nombre del producto."})
    repetido = Material.objects.filter(nombre__iexact=nombre).exclude(pk=excluir).first()
    if repetido:
        raise ValidationError({"nombre": f"Ya existe «{repetido.nombre}»."})
    return nombre


def _categoria_de(texto: str) -> CategoriaMaterial:
    if not " ".join((texto or "").split()):
        raise ValidationError({"categoria": "Escriba la categoría."})
    return categoria_por_nombre(texto)


@transaction.atomic
def guardar_fila(material: Material, datos: dict, usuario=None) -> Material:
    """
    Guarda una fila de la planilla: nombre, categoría, unidad, mínimo y stock.
    Si el stock escrito es distinto del que hay, se registra un ajuste por conteo físico.
    `stock_visto` es el stock que tenía la pantalla: si otra persona movió el material
    mientras tanto, no se pisa su movimiento y se pide revisar.
    """
    actual = Material.objects.select_for_update().get(pk=material.pk)
    if not actual.activo:
        raise ValidationError("El producto está inactivo: reactívelo desde su ficha para editarlo.")
    nombre = _nombre_libre(datos["nombre"], excluir=actual.pk)
    categoria = _categoria_de(datos["categoria"])
    stock, visto = datos["stock"], datos.get("stock_visto")
    if stock != actual.stock_actual and visto is not None and visto != actual.stock_actual:
        raise ValidationError({"stock": f"Mientras editaba se registró otro movimiento: ahora hay "
                                        f"{actual.stock_actual.normalize():f}. Revise y vuelva a escribirlo."})

    cambios = []
    for campo, valor in (("nombre", nombre), ("categoria", categoria), ("unidad_medida", datos["unidad"]),
                         ("stock_minimo", datos["minimo"])):
        if getattr(actual, campo) != valor:
            setattr(actual, campo, valor)
            cambios.append(campo)
    if cambios:
        actual.save(update_fields=cambios + ["actualizado_en"])
    if stock != actual.stock_actual:
        diferencia = stock - actual.stock_actual
        tipo = Tipo.AJUSTE_POSITIVO if diferencia > 0 else Tipo.AJUSTE_NEGATIVO
        registrar_movimiento(actual, tipo, abs(diferencia), MOTIVO_PLANILLA, usuario)
    actual.refresh_from_db()
    fechar_ultima_compra(actual, datos.get("fecha_compra"), datos.get("compra"), usuario)
    return actual


MOTIVO_FECHA_PLANILLA = "Fecha anotada desde la planilla"


def fechar_ultima_compra(material: Material, fecha, compra_id=None, usuario=None):
    """
    Columna «Comprado» de la planilla. Si el producto ya tenía compra, corrige su fecha (la que se veía en pantalla).
    Si no tenía, anota el stock actual como una compra de ese día solo para el historial (no suma al stock).
    Dejar la celda vacía no borra nada.
    """
    if not fecha:
        return None
    if compra_id:
        compra = material.compras.filter(pk=compra_id).first()
        if compra is None:
            raise ValidationError({"fecha_compra": "Esa compra ya no existe: recargue la página."})
        if compra.fecha_compra != fecha:
            compra.fecha_compra = fecha
            compra.save(update_fields=["fecha_compra", "actualizado_en"])
        return compra
    if material.compras.exists():
        raise ValidationError({"fecha_compra": "Mientras editaba se registró una compra de este producto: recargue la página."})
    if material.stock_actual <= 0:
        raise ValidationError({"fecha_compra": "Para anotar cuándo se compró, primero escriba cuánto hay en stock "
                                               "(o use el botón Compré)."})
    return registrar_compra(material, fecha, material.stock_actual, observacion=MOTIVO_FECHA_PLANILLA,
                            sumar_al_stock=False, usuario=usuario)


@transaction.atomic
def agregar_fila(datos: dict, usuario=None) -> Material:
    """Producto nuevo desde la última fila de la planilla (su stock entra como «Stock inicial»)."""
    material = Material(nombre=_nombre_libre(datos["nombre"]), categoria=_categoria_de(datos["categoria"]),
                        unidad_medida=datos["unidad"], stock_minimo=datos.get("minimo") or 0)
    material = crear_material(material, datos.get("stock") or None, usuario)
    fechar_ultima_compra(material, datos.get("fecha_compra"), None, usuario)
    return material


@transaction.atomic
def registrar_compra(material: Material, fecha_compra, cantidad: Decimal, *, proveedor: str = "", observacion: str = "",
                     sumar_al_stock: bool = True, usuario=None) -> CompraSuministro:
    """
    Anota una compra (pedido) de un suministro. Con `sumar_al_stock` registra además la entrada
    al stock; sin él solo queda como historial (compras pasadas que ya están contadas en el stock).
    """
    if cantidad is None or cantidad <= 0:
        raise ValidationError("La cantidad comprada debe ser mayor que cero.")
    if fecha_compra > timezone.localdate():
        raise ValidationError("La fecha de compra no puede ser futura.")
    proveedor, observacion = (proveedor or "").strip()[:120], (observacion or "").strip()[:255]
    movimiento = None
    if sumar_al_stock:
        motivo = f"Compra del {fecha_compra:%d/%m/%Y}" + (f" · {proveedor}" if proveedor else "")
        movimiento = registrar_movimiento(material, Tipo.ENTRADA, cantidad, motivo, usuario)
    return CompraSuministro.objects.create(
        material=material, fecha_compra=fecha_compra, cantidad=cantidad, proveedor=proveedor,
        observacion=observacion, movimiento=movimiento, registrado_por=usuario,
    )


@transaction.atomic
def eliminar_compra(compra: CompraSuministro):
    """Solo se borran las compras anotadas como historial: las que sumaron al stock tienen su entrada en el libro."""
    if compra.movimiento_id:
        raise ValidationError("Esta compra sumó al stock y su entrada no se puede borrar. "
                              "Corrija la fecha o los datos, o registre un ajuste si la cantidad estaba mal.")
    compra.delete()


MOTIVO_ELIMINADO = "Material eliminado del inventario"


@transaction.atomic
def eliminar_material(material: Material, usuario=None) -> bool:
    """
    Quita un material del inventario. Devuelve True si se borró del todo y False si quedó en el historial.

    - Sin movimientos ni compras (creado por error): se borra de la base.
    - Con historial: los movimientos no se pueden borrar, así que el material se marca como eliminado y
      deja de aparecer en la bodega, los filtros, el Excel y los reportes de existencias; su nombre
      queda libre. Si le quedaba stock, se registra la salida con un ajuste para que el libro cuadre.
    """
    actual = Material.objects.select_for_update().get(pk=material.pk)
    if not actual.movimientos.exists() and not actual.compras.exists():
        actual.delete()
        return True
    if actual.stock_actual > 0:
        if not actual.activo:  # el trigger no acepta movimientos de materiales inactivos
            actual.activo = True
            actual.save(update_fields=["activo", "actualizado_en"])
        registrar_movimiento(actual, Tipo.AJUSTE_NEGATIVO, actual.stock_actual, MOTIVO_ELIMINADO, usuario)
    actual.activo = False
    actual.eliminado_en = timezone.now()
    actual.eliminado_por = usuario
    actual.save(update_fields=["activo", "eliminado_en", "eliminado_por", "actualizado_en"])
    return False


@transaction.atomic
def cambiar_estado(material: Material) -> Material:
    material.activo = not material.activo
    material.save(update_fields=["activo", "actualizado_en"])
    return material


# --------------------------------------------------------------------------- lista de útiles (Excel / PDF)
def _buscar_material(nombre: str, por_nombre: dict) -> Material | None:
    from .lista_utiles import normalizar
    return por_nombre.get(normalizar(nombre))


def planificar_lista(lista) -> list[dict]:
    """
    Qué haría la carga de la lista, fila por fila, sin tocar nada:
    «nuevo» (se registra el material), «actualizar» (cambia stock, mínimo, unidad o categoría),
    «sin_cambios», «omitido» (material inactivo) o «error» (la fila no se carga).
    El stock del archivo es un conteo físico: la diferencia con el sistema se registra como ajuste.
    """
    from .lista_utiles import etiqueta_unidad, normalizar

    por_nombre = {normalizar(m.nombre): m for m in Material.objects.select_related("categoria")}
    plan = []
    for fila in lista.filas:
        paso = {"fila": fila.fila, "nombre": fila.nombre, "categoria": fila.categoria,
                "unidad": etiqueta_unidad(fila.unidad) if fila.unidad else "", "cambios": [], "errores": list(fila.errores),
                "stock_antes": None, "stock_despues": fila.stock_actual, "minimo": fila.stock_minimo}
        material = _buscar_material(fila.nombre, por_nombre) if fila.nombre else None
        if material is None and not paso["errores"]:
            if not fila.categoria:
                paso["errores"].append("Falta la categoría (es un producto nuevo).")
            if not fila.unidad:
                paso["errores"].append("Falta la unidad (es un producto nuevo).")
        if paso["errores"]:
            paso["accion"] = "error"
        elif material is None:
            paso["accion"] = "nuevo"
            paso["stock_despues"] = fila.stock_actual or Decimal(0)
            paso["minimo"] = fila.stock_minimo or Decimal(0)
            paso["cambios"].append("Material nuevo")
        else:
            paso.update(material_pk=material.pk, codigo=material.codigo, nombre=material.nombre,
                        stock_antes=material.stock_actual)
            if fila.stock_actual is None:
                paso["stock_despues"] = material.stock_actual
            if fila.stock_minimo is None:
                paso["minimo"] = material.stock_minimo
            if not material.activo:
                paso["accion"] = "omitido"
                paso["cambios"].append("Material inactivo: reactívelo para actualizarlo")
                plan.append(paso)
                continue
            if fila.stock_actual is not None and fila.stock_actual != material.stock_actual:
                diferencia = fila.stock_actual - material.stock_actual
                paso["cambios"].append(f"Stock {material.stock_actual.normalize():f} → {fila.stock_actual.normalize():f} "
                                       f"({'+' if diferencia > 0 else ''}{diferencia.normalize():f})")
            if fila.stock_minimo is not None and fila.stock_minimo != material.stock_minimo:
                paso["cambios"].append(f"Mínimo {material.stock_minimo.normalize():f} → {fila.stock_minimo.normalize():f}")
            if fila.unidad and fila.unidad != material.unidad_medida:
                paso["cambios"].append(f"Unidad {material.get_unidad_medida_display()} → {etiqueta_unidad(fila.unidad)}")
            if fila.categoria and normalizar(fila.categoria) != normalizar(material.categoria.nombre):
                paso["cambios"].append(f"Categoría {material.categoria.nombre} → {fila.categoria}")
            paso["accion"] = "actualizar" if paso["cambios"] else "sin_cambios"
        plan.append(paso)
    return plan


def motivo_lista(lista) -> str:
    motivo = "Conteo físico · lista de útiles"
    if lista.fecha:
        motivo += f" del {lista.fecha:%d/%m/%Y}"
    if lista.responsable:
        motivo += f" ({lista.responsable})"
    return motivo[:255]


@transaction.atomic
def aplicar_lista(lista, usuario=None) -> dict:
    """
    Carga la lista: registra los materiales nuevos (con su stock como «Stock inicial»), actualiza mínimo,
    unidad y categoría, y lleva el stock al valor del archivo con un ajuste por conteo físico.
    Todo o nada: si una fila falla, no se aplica ninguna. Las filas con error se saltan.
    """
    from .lista_utiles import normalizar

    motivo = motivo_lista(lista)
    totales = {"nuevos": 0, "actualizados": 0, "ajustes": 0, "sin_cambios": 0, "omitidos": 0, "errores": 0}
    for paso, fila in zip(planificar_lista(lista), lista.filas):
        accion = paso["accion"]
        if accion in ("error", "omitido", "sin_cambios"):
            totales[{"error": "errores", "omitido": "omitidos", "sin_cambios": "sin_cambios"}[accion]] += 1
            continue
        try:
            if accion == "nuevo":
                material = Material(nombre=fila.nombre, categoria=categoria_por_nombre(fila.categoria),
                                    unidad_medida=fila.unidad, stock_minimo=fila.stock_minimo or 0)
                crear_material(material, fila.stock_actual, usuario)
                totales["nuevos"] += 1
                continue

            material = Material.objects.select_related("categoria").get(pk=paso["material_pk"])
            campos = []
            if fila.stock_minimo is not None and fila.stock_minimo != material.stock_minimo:
                material.stock_minimo = fila.stock_minimo
                campos.append("stock_minimo")
            if fila.unidad and fila.unidad != material.unidad_medida:
                material.unidad_medida = fila.unidad
                campos.append("unidad_medida")
            if fila.categoria and normalizar(fila.categoria) != normalizar(material.categoria.nombre):
                material.categoria = categoria_por_nombre(fila.categoria)
                campos.append("categoria")
            if campos:
                material.save(update_fields=[*campos, "actualizado_en"])
            if fila.stock_actual is not None:
                actual = Material.objects.select_for_update().get(pk=material.pk).stock_actual
                if fila.stock_actual != actual:
                    tipo = Tipo.AJUSTE_POSITIVO if fila.stock_actual > actual else Tipo.AJUSTE_NEGATIVO
                    registrar_movimiento(material, tipo, abs(fila.stock_actual - actual), motivo, usuario)
                    totales["ajustes"] += 1
            totales["actualizados"] += 1
        except ValidationError as error:
            mensaje = "; ".join(error.messages)
            raise ValidationError(f"Fila {fila.fila} («{fila.nombre}»): {mensaje} No se cargó ninguna fila.") from error
    return totales
