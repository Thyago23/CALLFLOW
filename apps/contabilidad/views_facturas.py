"""
Facturación: comprobantes de venta internos de visas, paquetes y otros servicios, con sus cobros.
Dejan constancia de lo que compra cada cliente; no reemplazan la factura electrónica del SRI.
"""
from django.contrib import messages
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import servicios
from .empresa import con_empresa
from .forms import CobroForm, FacturaForm, LineaFacturaFormSet, MotivoForm
from .models import Cliente, Factura, LineaFactura
from .views import _errores, _rango


def _factura(request, pk):
    return get_object_or_404(Factura.objects.select_related("cliente", "vendedor", "registrado_por", "anulado_por",
                                                            "asiento", "empresa"),
                             pk=pk, empresa=request.empresa)


@con_empresa("contabilidad.view_factura")
def facturas(request):
    qs = servicios.facturas_con_saldo(Factura.objects.filter(empresa=request.empresa)
                                      .select_related("cliente", "vendedor")).order_by("-fecha", "-numero")
    estado, texto, tipo = request.GET.get("estado", ""), request.GET.get("q", "").strip(), request.GET.get("tipo", "")
    if estado == "pendientes":
        qs = qs.filter(estado=Factura.Estado.EMITIDA, saldo_pendiente__gt=0)
    elif estado == "pagadas":
        qs = qs.filter(estado=Factura.Estado.EMITIDA, saldo_pendiente__lte=0)
    elif estado == "anuladas":
        qs = qs.filter(estado=Factura.Estado.ANULADA)
    if tipo in LineaFactura.Tipo.values:
        qs = qs.filter(lineas__tipo=tipo).distinct()
    if texto:
        filtro = (Q(cliente__nombres__icontains=texto) | Q(cliente__identificacion__icontains=texto)
                  | Q(lineas__descripcion__icontains=texto))
        if texto.isdigit():
            filtro |= Q(numero=int(texto))
        qs = qs.filter(filtro).distinct()
    desde, hasta = _rango(request)
    if desde:
        qs = qs.filter(fecha__gte=desde)
    if hasta:
        qs = qs.filter(fecha__lte=hasta)
    vigentes = Factura.objects.filter(pk__in=qs.filter(estado=Factura.Estado.EMITIDA).values("pk"))
    vendido = vigentes.aggregate(total=Sum("total"), n=Count("pk"))
    cobrado = vigentes.aggregate(t=Sum("cobros__valor", filter=Q(cobros__anulado=False)))["t"] or 0
    por_tipo = {fila["tipo"]: fila["t"] for fila in LineaFactura.objects.filter(factura__in=vigentes)
                .values("tipo").annotate(t=Sum("subtotal"))}
    return render(request, "contabilidad/facturas.html", {
        "facturas": qs[:500], "estado": estado, "q": texto, "tipo": tipo, "desde": desde, "hasta": hasta,
        "tipos": LineaFactura.Tipo.choices, "seccion": "facturas",
        "totales": {"vendido": vendido["total"] or 0, "n": vendido["n"], "cobrado": cobrado,
                    "pendiente": (vendido["total"] or 0) - cobrado,
                    "por_tipo": [(e, por_tipo.get(v, 0)) for v, e in (("VISA", "Visas"), ("PAQUETE", "Paquetes"), ("OTRO", "Otros"))]}})


@con_empresa("contabilidad.add_factura")
def factura_crear(request):
    inicial = {}
    if request.GET.get("cliente", "").isdigit():
        inicial["cliente"] = int(request.GET["cliente"])
    form = FacturaForm(request.POST or None, initial=inicial, empresa=request.empresa)
    lineas = LineaFacturaFormSet(request.POST or None, prefix="lineas")
    if request.method == "POST" and form.is_valid() and lineas.is_valid():
        d = form.cleaned_data
        try:
            factura = servicios.emitir_factura(
                request.user, empresa=request.empresa, cliente=d["cliente"], fecha=d["fecha"], lineas=lineas.lineas(),
                forma_pago=d["forma_pago"], vendedor=d["vendedor"], observaciones=d["observaciones"])
        except ValidationError as error:
            _errores(form, error)
        else:
            messages.success(request, f"{factura} emitido a {factura.cliente.nombres} por ${factura.total:,.2f}. "
                                      f"Asiento N.º {factura.asiento.numero} contabilizado en el libro diario.")
            return redirect("contabilidad:factura_detalle", pk=factura.pk)
    return render(request, "contabilidad/factura_form.html", {
        "form": form, "lineas": lineas, "seccion": "facturas",
        "sin_clientes": not Cliente.objects.filter(empresa=request.empresa, activo=True).exists()})


@con_empresa("contabilidad.view_factura")
def factura_detalle(request, pk):
    factura = _factura(request, pk)
    pendiente = factura.pendiente()
    cobro_form = CobroForm(initial={"valor": pendiente if pendiente > 0 else None}, empresa=request.empresa)
    return render(request, "contabilidad/factura_detalle.html", {
        "factura": factura, "lineas": factura.lineas.all(), "cobrado": factura.cobrado(), "pendiente": pendiente,
        "cobros": factura.cobros.select_related("cuenta", "registrado_por").order_by("fecha", "pk"),
        "cobro_form": cobro_form, "motivo_form": MotivoForm(), "seccion": "facturas"})


@con_empresa("contabilidad.view_factura")
def factura_imprimir(request, pk):
    """El comprobante con la marca de Multivisas, listo para imprimir o guardar en PDF desde el navegador."""
    factura = _factura(request, pk)
    es_multivisas = factura.empresa.codigo == "MULTIVISAS"
    return render(request, "contabilidad/factura_imprimir.html", {
        "factura": factura, "lineas": factura.lineas.all(), "cobrado": factura.cobrado(), "pendiente": factura.pendiente(),
        "cobros": factura.cobros.filter(anulado=False).select_related("cuenta").order_by("fecha", "pk"),
        "logo": es_multivisas and finders.find("img/logo-multivisa-horizontal.png") is not None})


@con_empresa("contabilidad.add_movimientofinanciero")
def factura_cobrar(request, pk):
    factura = _factura(request, pk)
    form = CobroForm(request.POST or None, request.FILES or None, empresa=request.empresa)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            cobro = servicios.registrar_cobro(request.user, factura, cuenta=d["cuenta"], fecha=d["fecha"], valor=d["valor"],
                                              tipo=d["tipo"], referencia=d["referencia"], soporte=d.get("soporte"),
                                              soporte_mime=getattr(form, "soporte_mime", ""))
        except ValidationError as error:
            _errores(form, error)
        else:
            pendiente = factura.pendiente()
            messages.success(request, f"Cobro de ${cobro.valor:,.2f} registrado en {cobro.cuenta}. "
                                      + ("El comprobante quedó pagado." if pendiente <= 0 else f"Queda pendiente ${pendiente:,.2f}."))
            return redirect("contabilidad:factura_detalle", pk=factura.pk)
    return render(request, "contabilidad/formulario.html", {
        "form": form, "seccion": "facturas", "titulo": f"Cobro del {factura}",
        "volver": reverse("contabilidad:factura_detalle", args=[factura.pk]), "boton": "Registrar cobro",
        "secciones": [("Cobro", "cash-coin", f"{factura.cliente.nombres} · pendiente ${factura.pendiente():,.2f}.",
                       ["cuenta", "tipo", "fecha", "valor", "referencia", "soporte"])]})


@con_empresa("contabilidad.change_factura")
@require_POST
def factura_anular(request, pk):
    factura = _factura(request, pk)
    try:
        servicios.anular_factura(request.user, factura, request.POST.get("motivo", ""))
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    else:
        messages.success(request, f"{factura} anulado. Su asiento salió del libro diario.")
    return redirect("contabilidad:factura_detalle", pk=factura.pk)
