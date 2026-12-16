"""Vistas de documentos: entrega protegida de archivos, plantillas y contratos."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.db import transaction
from django.db.models import Count, Max
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.personal.models import Empleado

from . import contratos, importar
from .forms import GenerarContratoForm, PlantillaForm, validar_nombre
from .models import ContratoGenerado, Documento, PlantillaContrato


@login_required
@permission_required("documentos.view_documento", raise_exception=True)
def ver_documento(request, pk):
    """
    Los archivos no se publican en una carpeta abierta: solo se entregan a usuarios con permiso.
    """
    documento = get_object_or_404(Documento, pk=pk, eliminado=False)
    try:
        archivo = documento.archivo.open("rb")
    except FileNotFoundError as error:
        raise Http404("El archivo ya no está disponible.") from error
    # ?descargar=1 lo baja como archivo; si no, se abre en el navegador.
    respuesta = FileResponse(archivo, content_type=documento.tipo_mime, filename=documento.nombre_original,
                             as_attachment=request.GET.get("descargar") == "1")
    respuesta["X-Content-Type-Options"] = "nosniff"
    return respuesta


# --------------------------------------------------------------------------- plantillas de contrato

@login_required
@permission_required("documentos.view_plantillacontrato", raise_exception=True)
def plantillas(request):
    activas = list(PlantillaContrato.objects.filter(activa=True).annotate(usos=Count("contratos")).order_by("nombre"))
    # Contratos generados con cualquier versión: deciden si «Borrar» la elimina o la archiva.
    por_nombre = dict(ContratoGenerado.objects.filter(plantilla__nombre__in=[p.nombre for p in activas])
                      .values_list("plantilla__nombre").annotate(n=Count("pk")))
    for p in activas:
        p.usos_todas = por_nombre.get(p.nombre, 0)
    return render(request, "documentos/plantillas.html", {"plantillas": activas})


def _guardar_plantilla(request, form, anterior=None):
    """Guarda la plantilla; editar crea una versión nueva y desactiva la anterior."""
    with transaction.atomic():
        nueva = form.save(commit=False)
        if anterior:
            # Cada edición es una versión nueva: los contratos ya generados conservan su texto original.
            PlantillaContrato.objects.filter(pk=anterior.pk).update(activa=False)
            if nueva.nombre != anterior.nombre:
                # Cambió el nombre: las versiones anteriores lo siguen, para que la numeración continúe.
                PlantillaContrato.objects.filter(nombre=anterior.nombre).update(nombre=nueva.nombre)
            nueva.pk = None
            nueva.version = (PlantillaContrato.objects.filter(nombre=nueva.nombre).aggregate(v=Max("version"))["v"] or 0) + 1
        nueva.campos_variables = sorted(contratos.variables_en(nueva.contenido))
        nueva.activa = True
        nueva.save()
    messages.success(request, f"Plantilla «{nueva.nombre}» guardada (versión {nueva.version}).")
    return redirect("documentos:plantillas")


def _contexto_editor(form, **extra):
    return {"form": form, "variables": contratos.VARIABLES, **extra}


@login_required
@permission_required("documentos.add_plantillacontrato", raise_exception=True)
def plantilla_nueva(request):
    form = PlantillaForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        return _guardar_plantilla(request, form)
    return render(request, "documentos/plantilla_form.html", _contexto_editor(form))


@login_required
@permission_required("documentos.add_plantillacontrato", raise_exception=True)
def plantilla_editar(request, pk):
    """Edita una plantilla activa; al guardar queda como versión nueva."""
    anterior = get_object_or_404(PlantillaContrato, pk=pk, activa=True)
    form = PlantillaForm(request.POST or None, instance=PlantillaContrato(
        nombre=anterior.nombre, tipo_contrato=anterior.tipo_contrato, contenido=anterior.contenido, version=anterior.version,
        estilo=anterior.estilo, cargo=anterior.cargo,
    ))
    form.instance.pk = anterior.pk  # para que la validación del nombre la reconozca
    if request.method == "POST" and form.is_valid():
        form.instance.pk = None
        return _guardar_plantilla(request, form, anterior=anterior)
    return render(request, "documentos/plantilla_form.html", _contexto_editor(form, plantilla=anterior))


@login_required
@permission_required("documentos.add_plantillacontrato", raise_exception=True)
@require_POST
def plantilla_renombrar(request, pk):
    """Cambia el nombre de la plantilla (y de sus versiones anteriores) sin crear una versión nueva."""
    plantilla = get_object_or_404(PlantillaContrato, pk=pk, activa=True)
    try:
        nombre = validar_nombre(request.POST.get("nombre", ""), actual=plantilla.nombre)
    except ValidationError as error:
        messages.error(request, f"No se cambió el nombre: {' '.join(error.messages)}")
        return redirect("documentos:plantillas")
    if nombre != plantilla.nombre:
        with transaction.atomic():
            PlantillaContrato.objects.filter(nombre=plantilla.nombre).update(nombre=nombre)
        messages.success(request, f"La plantilla «{plantilla.nombre}» ahora se llama «{nombre}».")
    return redirect("documentos:plantillas")


@login_required
@permission_required("documentos.add_plantillacontrato", raise_exception=True)
@require_POST
def plantilla_borrar(request, pk):
    """
    Quita una plantilla de la lista. Si con ella (o con una versión anterior) ya se generaron contratos, se
    conserva desactivada, porque esos contratos la necesitan; si nunca se usó, se borra con todas sus versiones.
    """
    plantilla = get_object_or_404(PlantillaContrato, pk=pk, activa=True)
    familia = PlantillaContrato.objects.filter(nombre=plantilla.nombre)
    usos = ContratoGenerado.objects.filter(plantilla__in=familia).count()
    with transaction.atomic():
        if usos:
            PlantillaContrato.objects.filter(pk=plantilla.pk).update(activa=False)
        else:
            familia.delete()
    if usos:
        messages.success(request, f"Plantilla «{plantilla.nombre}» borrada de la lista. Se guarda archivada porque "
                                  f"{usos} contrato{'s' if usos != 1 else ''} se generaron con ella: esos contratos no cambian.")
    else:
        messages.success(request, f"Plantilla «{plantilla.nombre}» borrada.")
    return redirect("documentos:plantillas")


@login_required
@permission_required("documentos.add_plantillacontrato", raise_exception=True)
@require_POST
def plantilla_importar(request):
    """Lee un contrato que ya existe (Word, PDF o texto) y devuelve su texto para cargarlo en el editor. No guarda nada."""
    archivo = request.FILES.get("archivo")
    if archivo is None:
        return JsonResponse({"error": "Elija un archivo."}, status=400)
    try:
        texto = importar.texto_de_archivo(archivo, archivo.name)
    except importar.ArchivoIlegible as error:
        return JsonResponse({"error": str(error)}, status=400)
    nombre = " ".join(archivo.name.rsplit(".", 1)[0].replace("_", " ").split())[:100]
    return JsonResponse({"texto": texto, "nombre": nombre, "variables": len(contratos.variables_en(texto))})


@login_required
@permission_required("documentos.add_plantillacontrato", raise_exception=True)
@require_POST
def plantilla_vista_previa(request):
    """HTMX: muestra cómo queda la plantilla con datos de ejemplo mientras se escribe."""
    contenido = request.POST.get("contenido", "")
    return render(request, "documentos/_vista_previa.html", {
        "texto": contratos.llenar(contenido, contratos.datos_de_ejemplo()),
        "estilo": request.POST.get("estilo", "SIMPLE"),
        "desconocidas": sorted(contratos.variables_desconocidas(contenido)),
        "ejemplo": True,
    })


# --------------------------------------------------------------------------- contratos del empleado
def _form_contrato(request, empleado):
    return GenerarContratoForm(request.POST, empleado=empleado)


@login_required
@permission_required("documentos.add_contratogenerado", raise_exception=True)
@require_POST
def contrato_vista_previa(request, empleado_pk):
    """HTMX: el contrato con los datos reales del empleado, antes de generar el PDF."""
    empleado = get_object_or_404(Empleado.objects.select_related("cargo"), pk=empleado_pk)
    form = _form_contrato(request, empleado)
    if not form.is_valid():
        return render(request, "documentos/_vista_previa.html", {"errores": form.errors})
    plantilla = form.cleaned_data["plantilla"]
    datos = contratos.datos_del_empleado(
        empleado, fecha_inicio=form.cleaned_data["fecha_inicio"], fecha_fin=form.cleaned_data["fecha_fin"],
        salario=form.cleaned_data["salario"],
    )
    return render(request, "documentos/_vista_previa.html", {
        "texto": contratos.llenar(plantilla.contenido, datos),
        "estilo": plantilla.estilo,
        "faltantes": contratos.faltantes(plantilla.contenido, datos),
    })


@login_required
@permission_required("documentos.add_contratogenerado", raise_exception=True)
@require_POST
def contrato_generar(request, empleado_pk):
    """Genera el contrato del empleado con la plantilla elegida y lo guarda en su expediente."""
    empleado = get_object_or_404(Empleado.objects.select_related("cargo"), pk=empleado_pk)
    form = _form_contrato(request, empleado)
    destino = reverse("personal:empleado_detalle", args=[empleado.pk]) + "#contratos"
    if not form.is_valid():
        errores = [e for lista in form.errors.values() for e in lista]
        messages.error(request, "No se generó el contrato: " + " ".join(errores))
        return redirect(destino)
    with transaction.atomic():
        contrato = contratos.generar_contrato(
            empleado, form.cleaned_data["plantilla"], fecha_inicio=form.cleaned_data["fecha_inicio"],
            fecha_fin=form.cleaned_data["fecha_fin"], salario=form.cleaned_data["salario"], usuario=request.user,
        )
    faltan = contratos.faltantes(contrato.plantilla.contenido, contrato.datos_utilizados)
    aviso = f" Quedaron espacios en blanco para completar a mano: {', '.join(v.descripcion.lower() for v in faltan)}." if faltan else ""
    messages.success(request, f"Contrato generado y guardado en el expediente.{aviso}")
    return redirect(destino)


@login_required
@permission_required("documentos.add_contratogenerado", raise_exception=True)
@require_POST
def contrato_revisado(request, pk):
    """El administrador revisó el contrato que el sistema generó al registrar al empleado."""
    from django.utils import timezone

    from .models import ContratoGenerado

    contrato = get_object_or_404(ContratoGenerado.objects.select_related("empleado"), pk=pk, automatico=True)
    if contrato.revisado_en is None:
        contrato.revisado_en, contrato.revisado_por = timezone.now(), request.user
        contrato.save(update_fields=["revisado_en", "revisado_por", "actualizado_en"])
        messages.success(request, "Contrato marcado como revisado.")
    return redirect(reverse("personal:empleado_detalle", args=[contrato.empleado_id]) + "#contratos")


@login_required
@permission_required("documentos.delete_contratogenerado", raise_exception=True)
@require_POST
def contrato_eliminar(request, pk):
    """
    Elimina un contrato que ya no se usa (reemplazado o generado de más). Su PDF sale del expediente con
    borrado lógico: el archivo se conserva por la política de retención.
    """
    from .models import ContratoGenerado

    with transaction.atomic():
        contrato = get_object_or_404(
            ContratoGenerado.objects.select_for_update().select_related("plantilla", "documento"), pk=pk
        )
        empleado_id, nombre, documento = contrato.empleado_id, contrato.plantilla.nombre, contrato.documento
        contrato.delete()
        documento.eliminado = True
        documento.save(update_fields=["eliminado", "actualizado_en"])
    messages.success(request, f"Se eliminó el contrato «{nombre}».")
    return redirect(reverse("personal:empleado_detalle", args=[empleado_id]) + "#contratos")
