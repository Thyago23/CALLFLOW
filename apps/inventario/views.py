"""Vistas del inventario de materiales: listado, alta, detalle y movimientos."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.core import validadores
from . import duracion, lista_utiles, servicios
from .forms import (CargarListaForm, CompraEditarForm, CompraForm, CompraRapidaForm, FilaPlanillaForm, MaterialForm,
                    MovimientoForm, MovimientoRapidoForm, NuevaFilaPlanillaForm)
from .models import CategoriaMaterial, CompraSuministro, Material, MovimientoInventario


def _es_htmx(request) -> bool:
    return request.headers.get("HX-Request") == "true"


# --------------------------------------------------------------------------- existencias: la planilla (SCRUM-25 / 27)
ESTADOS_FILTRO = {"reabastecer", "agotados", "bajo", "inactivos", "activos"}


def _filtrar_materiales(request):
    """Búsqueda, categoría y estado de la planilla. Sin filtro de estado se ven los activos."""
    qs = Material.objects.select_related("categoria")
    texto = request.GET.get("q", "").strip()
    if texto:
        qs = qs.filter(Q(nombre__icontains=texto) | Q(codigo__icontains=texto) | Q(descripcion__icontains=texto))
    categoria = request.GET.get("categoria", "")
    if categoria.isdigit():
        qs = qs.filter(categoria_id=int(categoria))
    estado = request.GET.get("estado", "")
    estado = estado if estado in ESTADOS_FILTRO else ""
    if estado == "inactivos":
        qs = qs.filter(activo=False)
    else:
        qs = qs.filter(activo=True)
    if estado == "reabastecer":  # como el Excel: queda algo pero está en o bajo el mínimo
        qs = qs.filter(stock_actual__gt=0, stock_actual__lte=F("stock_minimo"))
    elif estado == "agotados":
        qs = qs.filter(stock_actual__lte=0)
    elif estado == "bajo":  # reabastecer + agotados (enlace del tablero de inicio)
        qs = qs.filter(stock_actual__lte=F("stock_minimo"))
    return qs, texto, categoria, estado


def _contexto_resumen() -> dict:
    """Indicadores y resumen por categoría de toda la bodega (no dependen de los filtros)."""
    activos = list(Material.objects.filter(activo=True).select_related("categoria"))
    return {
        "resumen": servicios.resumen_bodega(),
        "resumen_planilla": {
            "productos": len(activos),
            "reabastecer": sum(1 for m in activos if m.estado_lista == "REABASTECER"),
            "agotados": sum(1 for m in activos if m.estado_lista == "AGOTADO"),
            "por_pedir": sum(1 for d in duracion.duraciones() if d.nivel in ("vencido", "pronto")),
        },
        "resumen_categorias": _resumen_por_categoria(activos),
    }


@login_required
@permission_required("inventario.view_material", raise_exception=True)
def materiales(request):
    """Existencias en una planilla editable con el mismo formato del Excel «Lista y control de útiles»."""
    qs, texto, categoria, estado = _filtrar_materiales(request)
    materiales_lista = _con_ultimo_movimiento(qs)
    contexto = {
        "materiales": materiales_lista, "q": texto, "categoria": categoria, "estado": estado,
        "planilla": sorted(materiales_lista, key=lambda m: (m.categoria.nombre.lower(), m.nombre.lower())),
        "hoy": timezone.localdate(),
        "categorias": CategoriaMaterial.objects.annotate(
            n=Count("materiales", filter=Q(materiales__activo=True))).filter(n__gt=0).order_by("nombre"),
        "todas_categorias": CategoriaMaterial.objects.order_by("nombre").values_list("nombre", flat=True),
        "unidades": Material.Unidad.choices,
        "editable": request.user.has_perms(["inventario.change_material", "inventario.add_movimientoinventario"]),
        "puede_agregar": request.user.has_perms(["inventario.add_material", "inventario.add_movimientoinventario"]),
        "oob": _es_htmx(request),
        **_contexto_resumen(),
    }
    plantilla = "inventario/_materiales_tabla.html" if _es_htmx(request) else "inventario/materiales.html"
    return render(request, plantilla, contexto)


def _numero(valor) -> str:
    """Decimal para un <input type=number>: 5 en vez de 5.00."""
    return f"{valor.normalize():f}" if valor is not None else ""


def _datos_fila(m) -> dict:
    """Lo que la planilla muestra de un producto (para refrescar la fila sin recargar la página)."""
    return {
        "valores": {"categoria": m.categoria.nombre, "nombre": m.nombre, "unidad": m.unidad_medida,
                    "stock": _numero(m.stock_actual), "minimo": _numero(m.stock_minimo), "stock_visto": _numero(m.stock_actual),
                    "fecha_compra": m.ultima_compra.isoformat() if m.ultima_compra else "",
                    "compra": m.ultima_compra_id or ""},
        "calculado": {"comprar": _numero(m.cantidad_a_comprar), "estado": m.estado_lista,
                      "registrado": timezone.localtime(m.ultimo_registro).strftime("%d/%m/%Y") if m.ultimo_registro else "—",
                      "responsable": m.ultimo_responsable or "—"},
    }


def _errores(error) -> dict:
    if hasattr(error, "error_dict"):
        return {campo: mensajes[0] for campo, mensajes in error.message_dict.items()}
    return {"__all__": error.messages[0]}


def _respuesta_planilla(request, evento: str, datos: dict, *, recargar=False):
    """Respuesta de la planilla: los indicadores se repintan (oob) y la fila se actualiza con un evento."""
    import json

    estado = request.POST.get("estado_filtro", "")
    respuesta = render(request, "inventario/_resumen_planilla.html",
                       {"oob": True, "estado": estado if estado in ESTADOS_FILTRO else "", **_contexto_resumen()})
    eventos = {evento: datos}
    if recargar:
        eventos["inventarioActualizado"] = True
    respuesta["HX-Trigger"] = json.dumps(eventos)
    return respuesta


@login_required
@permission_required(["inventario.change_material", "inventario.add_movimientoinventario"], raise_exception=True)
@require_POST
def planilla_guardar(request, pk):
    """Guarda una fila editada en la planilla (se llama al cambiar cualquier celda)."""
    material = get_object_or_404(Material, pk=pk)
    form = FilaPlanillaForm(request.POST)
    errores = {}
    if form.is_valid():
        try:
            servicios.guardar_fila(material, form.cleaned_data, request.user)
        except ValidationError as error:
            errores = _errores(error)
    else:
        errores = {campo: lista[0] for campo, lista in form.errors.items()}
    m = _con_ultimo_movimiento(Material.objects.filter(pk=pk).select_related("categoria"))[0]
    datos = {"pk": pk, "ok": not errores, "errores": errores, **_datos_fila(m)}
    # Guardado: las celdas muestran el valor como quedó. Con error se deja lo escrito para corregirlo,
    # salvo si otra persona movió el stock: entonces la celda vuelve al valor real.
    if not errores:
        datos["corregir"] = list(datos["valores"])
    elif "otro movimiento" in errores.get("stock", ""):
        datos["corregir"] = ["stock", "stock_visto"]
    else:
        datos["corregir"] = []
    return _respuesta_planilla(request, "planillaFila", datos)


@login_required
@permission_required(["inventario.add_material", "inventario.add_movimientoinventario"], raise_exception=True)
@require_POST
def planilla_agregar(request):
    """Agrega un producto desde la última fila de la planilla."""
    form = NuevaFilaPlanillaForm(request.POST)
    if not form.is_valid():
        return _respuesta_planilla(request, "planillaNueva",
                                   {"ok": False, "errores": {c: lista[0] for c, lista in form.errors.items()}})
    try:
        material = servicios.agregar_fila(form.cleaned_data, request.user)
    except ValidationError as error:
        return _respuesta_planilla(request, "planillaNueva", {"ok": False, "errores": _errores(error)})
    return _respuesta_planilla(request, "planillaNueva", {"ok": True, "nombre": material.nombre, "codigo": material.codigo},
                               recargar=True)


def _con_ultimo_movimiento(qs) -> list:
    """
    Agrega a cada material las columnas Registrado, Comprado y Responsable de la planilla: cuándo se anotó su último
    movimiento en el sistema, el día de su última compra (el de la factura) y quién hizo ese último movimiento.
    """
    from django.contrib.auth import get_user_model
    from django.db.models import OuterRef, Subquery

    ultimo = MovimientoInventario.objects.filter(material=OuterRef("pk")).order_by("-fecha", "-pk")
    compra = CompraSuministro.objects.filter(material=OuterRef("pk")).order_by("-fecha_compra", "-pk")
    materiales = list(qs.annotate(ultimo_registro=Subquery(ultimo.values("fecha")[:1]),
                                  ultima_compra=Subquery(compra.values("fecha_compra")[:1]),
                                  ultima_compra_id=Subquery(compra.values("pk")[:1]),
                                  ultimo_responsable_id=Subquery(ultimo.values("responsable")[:1])))
    ids = {m.ultimo_responsable_id for m in materiales if m.ultimo_responsable_id}
    nombres = {u.pk: u.get_full_name() or u.get_username() for u in get_user_model().objects.filter(pk__in=ids)}
    for m in materiales:
        m.ultimo_responsable = nombres.get(m.ultimo_responsable_id, "")
        m.stock_txt, m.minimo_txt = _numero(m.stock_actual), _numero(m.stock_minimo)
    return materiales


def _resumen_por_categoria(materiales) -> list[dict]:
    """Como la hoja «Resumen» del Excel: productos, por reabastecer y agotados de cada categoría."""
    resumen = {}
    for m in materiales:
        fila = resumen.setdefault(m.categoria.nombre, {"categoria": m.categoria.nombre, "total": 0, "reabastecer": 0, "agotados": 0})
        fila["total"] += 1
        fila["reabastecer"] += m.estado_lista == "REABASTECER"
        fila["agotados"] += m.estado_lista == "AGOTADO"
    return sorted(resumen.values(), key=lambda f: f["categoria"].lower())


def _guardar_material(request, form, nuevo: bool):
    """Guarda el material (crea la categoría si se escribió una nueva) y su stock inicial."""
    datos = form.cleaned_data
    material = form.save(commit=False)
    with transaction.atomic():
        if not datos.get("categoria") and datos.get("categoria_nueva"):
            material.categoria = servicios.categoria_por_nombre(datos["categoria_nueva"])
        if nuevo:
            servicios.crear_material(material, datos.get("stock_inicial"), request.user)
        else:
            material.save()
    return material


@login_required
@permission_required("inventario.add_material", raise_exception=True)
def material_crear(request):
    """Registra un material nuevo; el código lo asigna el sistema."""
    form = MaterialForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            material = _guardar_material(request, form, nuevo=True)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, f"Material «{material.nombre}» registrado con el código {material.codigo}.")
            return redirect("inventario:material_detalle", pk=material.pk)
    return render(request, "inventario/material_form.html", {"form": form, "nuevo": True})


@login_required
@permission_required("inventario.change_material", raise_exception=True)
def material_editar(request, pk):
    material = get_object_or_404(Material, pk=pk)
    form = MaterialForm(request.POST or None, instance=material)
    if request.method == "POST" and form.is_valid():
        _guardar_material(request, form, nuevo=False)
        messages.success(request, f"Material «{material.nombre}» actualizado.")
        return redirect("inventario:material_detalle", pk=material.pk)
    return render(request, "inventario/material_form.html", {"form": form, "nuevo": False, "material": material})


@login_required
@permission_required("inventario.view_material", raise_exception=True)
def material_detalle(request, pk):
    material = get_object_or_404(Material.objects.select_related("categoria"), pk=pk)
    movimientos = material.movimientos.select_related("responsable", "compra").order_by("-fecha", "-pk")[:200]
    return render(request, "inventario/material_detalle.html", {
        "material": material, "movimientos": movimientos, "duracion": duracion.duracion_de(material)})


@login_required
@permission_required("inventario.change_material", raise_exception=True)
@require_POST
def material_estado(request, pk):
    material = servicios.cambiar_estado(get_object_or_404(Material, pk=pk))
    estado = "reactivó" if material.activo else "desactivó (ya no admite movimientos)"
    messages.success(request, f"Se {estado} «{material.nombre}».")
    return redirect("inventario:material_detalle", pk=material.pk)


@login_required
@permission_required("inventario.delete_material", raise_exception=True)
@require_POST
def material_eliminar(request, pk):
    """Quita el material del inventario (desde la planilla o desde su ficha)."""
    material = get_object_or_404(Material, pk=pk)
    nombre = material.nombre
    borrado = servicios.eliminar_material(material, request.user)
    texto = (f"Se eliminó «{nombre}»." if borrado else
             f"Se eliminó «{nombre}» del inventario. Su historial de movimientos y compras se conserva en «Historial».")
    if _es_htmx(request):
        respuesta = render(request, "inventario/_aviso_bodega.html", {"texto": texto})
        respuesta["HX-Trigger"] = "inventarioActualizado"
        return respuesta
    messages.success(request, texto)
    return redirect("inventario:materiales")


# --------------------------------------------------------------------------- movimientos (SCRUM-26)
@login_required
@permission_required("inventario.view_movimientoinventario", raise_exception=True)
def movimientos(request):
    """Historial de movimientos con filtros por tipo, material y fechas."""
    qs = MovimientoInventario.objects.select_related("material", "responsable", "compra").order_by("-fecha", "-pk")
    tipo = request.GET.get("tipo", "")
    if tipo in MovimientoInventario.Tipo.values:
        qs = qs.filter(tipo=tipo)
    material = request.GET.get("material", "")
    if material.isdigit():
        qs = qs.filter(material_id=int(material))
    desde, hasta = validadores.fecha(request.GET.get("desde") or ""), validadores.fecha(request.GET.get("hasta") or "")
    if desde:
        qs = qs.filter(fecha__date__gte=desde)
    if hasta:
        qs = qs.filter(fecha__date__lte=hasta)
    contexto = {
        "movimientos": qs[:300], "tipo": tipo, "material": material, "desde": desde, "hasta": hasta,
        "tipos": MovimientoInventario.Tipo.choices, "lista_materiales": Material.objects.order_by("nombre"),
    }
    plantilla = "inventario/_movimientos_tabla.html" if _es_htmx(request) else "inventario/movimientos.html"
    return render(request, plantilla, contexto)


@login_required
@permission_required("inventario.add_movimientoinventario", raise_exception=True)
def movimiento_crear(request):
    """Registra un movimiento de inventario (por defecto, una salida)."""
    inicial = {"tipo": MovimientoInventario.Tipo.SALIDA}
    if request.GET.get("material", "").isdigit():
        inicial["material"] = int(request.GET["material"])
    if request.GET.get("tipo") in MovimientoInventario.Tipo.values:
        inicial["tipo"] = request.GET["tipo"]
    form = MovimientoForm(request.POST or None, initial=inicial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            movimiento = servicios.registrar_movimiento(d["material"], d["tipo"], d["cantidad"], d["motivo"], request.user)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            _avisar_movimiento(request, movimiento)
            if request.POST.get("seguir"):  # «Guardar y registrar otro»
                return redirect(f"{request.path}?tipo={movimiento.tipo}")
            return redirect("inventario:material_detalle", pk=movimiento.material_id)
    materiales_activos = form.fields["material"].queryset
    datos_materiales = {str(m.pk): {"stock": float(m.stock_actual), "minimo": float(m.stock_minimo),
                                    "unidad": m.get_unidad_medida_display().lower(), "categoria": str(m.categoria)}
                        for m in materiales_activos}
    return render(request, "inventario/movimiento_form.html", {"form": form, "datos_materiales": datos_materiales})


def _texto_movimiento(movimiento) -> tuple[str, bool]:
    """Mensaje para el usuario y si el material quedó en o bajo el mínimo."""
    m = movimiento.material
    texto = (f"{movimiento.get_tipo_display()} de {movimiento.cantidad.normalize():f} registrada. "
             f"Stock de «{m.nombre}»: {movimiento.stock_resultante.normalize():f}.")
    if m.activo and m.stock_actual <= m.stock_minimo:
        return texto + f" Quedó en o bajo el mínimo ({m.stock_minimo.normalize():f}): se avisó a los administradores.", True
    return texto, False


def _avisar_movimiento(request, movimiento):
    texto, bajo = _texto_movimiento(movimiento)
    (messages.warning if bajo else messages.success)(request, texto)


@login_required
@permission_required("inventario.add_movimientoinventario", raise_exception=True)
def movimiento_rapido(request, pk):
    """Ventana rápida (HTMX) para registrar una entrada o salida sin salir de la bodega."""
    material = get_object_or_404(Material.objects.select_related("categoria"), pk=pk)
    tipo = request.GET.get("tipo")
    if not _es_htmx(request):
        destino = f"{reverse('inventario:movimiento_crear')}?material={material.pk}"
        return redirect(destino + (f"&tipo={tipo}" if tipo in MovimientoInventario.Tipo.values else ""))
    inicial = {"tipo": tipo if tipo in MovimientoInventario.Tipo.values else MovimientoInventario.Tipo.SALIDA}
    form = MovimientoRapidoForm(request.POST or None, initial=inicial)
    origen = request.POST.get("origen") or request.GET.get("origen", "")
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            movimiento = servicios.registrar_movimiento(material, d["tipo"], d["cantidad"], d["motivo"], request.user)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            if origen == "detalle":  # la ficha se recarga entera para mostrar el historial nuevo
                _avisar_movimiento(request, movimiento)
                return HttpResponse(headers={"HX-Refresh": "true"})
            texto, bajo = _texto_movimiento(movimiento)
            respuesta = render(request, "inventario/_movimiento_hecho.html",
                               {"texto": texto, "bajo": bajo, "movimiento": movimiento})
            respuesta["HX-Trigger"] = "inventarioActualizado"
            return respuesta
        material.refresh_from_db()
    return render(request, "inventario/_movimiento_rapido.html", {"form": form, "material": material, "origen": origen})


# --------------------------------------------------------------------------- lista de útiles (Excel / PDF)
CLAVE_LISTA = "inventario_lista_cargada"
TIPOS_ARCHIVO = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}


@login_required
@permission_required("inventario.view_material", raise_exception=True)
def lista_descargar(request, formato):
    """El inventario actual en el formato «Lista y control de útiles», para revisarlo, imprimirlo o llenarlo."""
    if formato not in TIPOS_ARCHIVO:
        raise Http404
    materiales = (Material.objects.filter(activo=True).select_related("categoria")
                  .order_by("categoria__nombre", "nombre"))
    hoy = timezone.localdate()
    responsable = request.user.get_full_name() or request.user.get_username()
    generar = lista_utiles.generar_excel if formato == "xlsx" else lista_utiles.generar_pdf
    respuesta = HttpResponse(generar(materiales, fecha=hoy, responsable=responsable), content_type=TIPOS_ARCHIVO[formato])
    respuesta["Content-Disposition"] = f'attachment; filename="{lista_utiles.nombre_archivo(hoy, formato)}"'
    return respuesta


def _vista_previa(request, lista, form=None, error=None):
    plan = servicios.planificar_lista(lista)
    conteo = {accion: sum(1 for p in plan if p["accion"] == accion)
              for accion in ("nuevo", "actualizar", "sin_cambios", "omitido", "error")}
    return render(request, "inventario/lista_cargar.html", {
        "form": form or CargarListaForm(), "lista": lista, "plan": plan, "conteo": conteo,
        "aplicables": conteo["nuevo"] + conteo["actualizar"], "error": error,
        "motivo": servicios.motivo_lista(lista),
    })


@login_required
@permission_required(["inventario.add_material", "inventario.change_material", "inventario.add_movimientoinventario"],
                     raise_exception=True)
def lista_cargar(request):
    """Sube la lista llenada (Excel o PDF), muestra lo que cambiaría y lo aplica al confirmar."""
    if request.method == "POST" and "cancelar" in request.POST:
        request.session.pop(CLAVE_LISTA, None)
        messages.info(request, "Se descartó la lista cargada.")
        return redirect("inventario:lista_cargar")

    if request.method == "POST" and "confirmar" in request.POST:
        datos = request.session.get(CLAVE_LISTA)
        if not datos:
            messages.warning(request, "La lista ya se aplicó o expiró. Súbala de nuevo.")
            return redirect("inventario:lista_cargar")
        lista = lista_utiles.Lista.de_dict(datos)
        try:
            totales = servicios.aplicar_lista(lista, request.user)
        except ValidationError as error:
            return _vista_previa(request, lista, error="; ".join(error.messages))
        request.session.pop(CLAVE_LISTA, None)
        partes = [f"{totales['nuevos']} material{'es' if totales['nuevos'] != 1 else ''} nuevo{'s' if totales['nuevos'] != 1 else ''}",
                  f"{totales['actualizados']} actualizado{'s' if totales['actualizados'] != 1 else ''}",
                  f"{totales['ajustes']} ajuste{'s' if totales['ajustes'] != 1 else ''} de stock"]
        messages.success(request, f"Lista «{lista.archivo}» cargada: " + ", ".join(partes) + ".")
        if totales["errores"] or totales["omitidos"]:
            messages.warning(request, f"No se cargaron {totales['errores'] + totales['omitidos']} fila(s) con errores o de materiales inactivos.")
        return redirect("inventario:materiales")

    form = CargarListaForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            lista = lista_utiles.leer_archivo(form.cleaned_data["archivo"])
        except ValidationError as error:
            form.add_error("archivo", error)
        else:
            request.session[CLAVE_LISTA] = lista.a_dict()
            return _vista_previa(request, lista, form=CargarListaForm())
    return render(request, "inventario/lista_cargar.html", {"form": form})


# --------------------------------------------------------------------------- compras y duración de suministros
# Usan los permisos que ya tiene administración en la bodega: ver materiales para consultar y
# registrar movimientos para anotar o corregir compras (una compra suma al stock).
VER_BODEGA = "inventario.view_material"
GESTIONAR_COMPRAS = "inventario.add_movimientoinventario"
TIPOS_REPORTE = {"xlsx": TIPOS_ARCHIVO["xlsx"], "pdf": TIPOS_ARCHIVO["pdf"]}


def _filtros_duracion(request):
    categoria = request.GET.get("categoria", "")
    categoria_obj = CategoriaMaterial.objects.filter(pk=int(categoria)).first() if categoria.isdigit() else None
    return request.GET.get("q", "").strip(), categoria_obj


@login_required
@permission_required(VER_BODEGA, raise_exception=True)
def compras(request):
    """Cuánto dura cada suministro: última compra, duración promedio y cuándo toca volver a pedir."""
    texto, categoria = _filtros_duracion(request)
    lista = duracion.duraciones(categoria=categoria, texto=texto)
    contexto = {
        "lista": lista, "q": texto, "categoria": str(categoria.pk) if categoria else "",
        "categorias": CategoriaMaterial.objects.filter(materiales__compras__isnull=False).distinct().order_by("nombre"),
        "sin_compras": duracion.sin_compras(categoria) if not texto else Material.objects.none(),
        "vencidos": sum(1 for d in lista if d.nivel == "vencido"),
        "pronto": sum(1 for d in lista if d.nivel == "pronto"),
        "consulta": request.GET.urlencode(),
    }
    return render(request, "inventario/compras.html", contexto)


@login_required
@permission_required(GESTIONAR_COMPRAS, raise_exception=True)
def compra_crear(request):
    """Registra la compra (pedido) de un suministro y, si se indica, la suma al stock."""
    inicial = {"fecha_compra": timezone.localdate(), "sumar_al_stock": True}
    if request.GET.get("material", "").isdigit():
        inicial["material"] = int(request.GET["material"])
    form = CompraForm(request.POST or None, initial=inicial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            compra = servicios.registrar_compra(
                d["material"], d["fecha_compra"], d["cantidad"], proveedor=d["proveedor"], observacion=d["observacion"],
                sumar_al_stock=d["sumar_al_stock"], usuario=request.user)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            texto = f"Compra de «{compra.material.nombre}» del {compra.fecha_compra:%d/%m/%Y} registrada"
            texto += f"; el stock quedó en {compra.movimiento.stock_resultante.normalize():f}." if compra.movimiento else " como historial."
            messages.success(request, texto)
            if request.POST.get("seguir"):
                return redirect("inventario:compra_crear")
            return redirect("inventario:material_detalle", pk=compra.material_id)
    return render(request, "inventario/compra_form.html", {"form": form, "nueva": True})


@login_required
@permission_required(GESTIONAR_COMPRAS, raise_exception=True)
def compra_editar(request, pk):
    """Corrige la fecha, el proveedor o la observación de una compra (y la cantidad si fue solo historial)."""
    compra = get_object_or_404(CompraSuministro.objects.select_related("material"), pk=pk)
    form = CompraEditarForm(request.POST or None, instance=compra)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Compra del {compra.fecha_compra:%d/%m/%Y} actualizada.")
        return redirect("inventario:material_detalle", pk=compra.material_id)
    return render(request, "inventario/compra_form.html", {"form": form, "nueva": False, "compra": compra})


@login_required
@permission_required(GESTIONAR_COMPRAS, raise_exception=True)
@require_POST
def compra_eliminar(request, pk):
    compra = get_object_or_404(CompraSuministro, pk=pk)
    try:
        servicios.eliminar_compra(compra)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, f"Se borró la compra del {compra.fecha_compra:%d/%m/%Y}.")
    return redirect("inventario:material_detalle", pk=compra.material_id)


@login_required
@permission_required(VER_BODEGA, raise_exception=True)
def compras_descargar(request, formato):
    """Reporte de duración de suministros en Excel o PDF, con los mismos filtros de la pantalla."""
    if formato not in TIPOS_REPORTE:
        raise Http404
    texto, categoria = _filtros_duracion(request)
    lista = duracion.duraciones(categoria=categoria, texto=texto)
    hoy = timezone.localdate()
    filtro = " · ".join(p for p in [f"Categoría: {categoria}" if categoria else "", f"Búsqueda: {texto}" if texto else ""] if p)
    if formato == "xlsx":
        contenido = duracion.generar_excel(lista, hoy=hoy, filtro=filtro,
                                           responsable=request.user.get_full_name() or request.user.get_username())
    else:
        contenido = duracion.generar_pdf(lista, hoy=hoy, usuario=request.user, filtro=filtro)
    respuesta = HttpResponse(contenido, content_type=TIPOS_REPORTE[formato])
    respuesta["Content-Disposition"] = f'attachment; filename="{duracion.nombre_archivo(hoy, formato)}"'
    return respuesta


@login_required
@permission_required(GESTIONAR_COMPRAS, raise_exception=True)
def compra_rapida(request, pk):
    """Ventana «Compré» de la planilla: anota la compra con su fecha y la suma al stock."""
    material = get_object_or_404(Material.objects.select_related("categoria"), pk=pk)
    if not _es_htmx(request):
        return redirect(f"{reverse('inventario:compra_crear')}?material={material.pk}")
    form = CompraRapidaForm(request.POST or None, initial={"fecha_compra": timezone.localdate()})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            compra = servicios.registrar_compra(material, d["fecha_compra"], d["cantidad"], proveedor=d["proveedor"],
                                                usuario=request.user)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            texto, bajo = _texto_movimiento(compra.movimiento)
            texto = f"Compra del {compra.fecha_compra:%d/%m/%Y} registrada. " + texto.split(" registrada. ", 1)[-1]
            respuesta = render(request, "inventario/_movimiento_hecho.html",
                               {"texto": texto, "bajo": bajo, "movimiento": compra.movimiento})
            respuesta["HX-Trigger"] = "inventarioActualizado"
            return respuesta
    return render(request, "inventario/_compra_rapida.html", {"form": form, "material": material})
