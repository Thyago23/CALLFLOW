"""Da de alta el reporte «Duración de suministros» (solo administración)."""
from django.db import migrations

CODIGO = "INVENTARIO_DURACION"


def crear(apps, schema_editor):
    TipoReporte = apps.get_model("reportes", "TipoReporte")
    TipoReporte.objects.update_or_create(codigo=CODIGO, defaults={
        "nombre": "Duración de suministros",
        "modulo": "ADMINISTRATIVO",
        "descripcion": "Cuánto dura cada material entre una compra y el siguiente pedido, con el promedio y la fecha "
                       "estimada del próximo pedido.",
        "filtros_disponibles": ["categoria"],
        "roles_permitidos": ["ADMINISTRADOR"],
    })


def quitar(apps, schema_editor):
    TipoReporte = apps.get_model("reportes", "TipoReporte")
    ReporteGenerado = apps.get_model("reportes", "ReporteGenerado")
    ReporteGenerado.objects.filter(tipo__codigo=CODIGO).delete()
    TipoReporte.objects.filter(codigo=CODIGO).delete()


class Migration(migrations.Migration):
    dependencies = [("reportes", "0005_roles_con_contador")]

    operations = [migrations.RunPython(crear, quitar)]
