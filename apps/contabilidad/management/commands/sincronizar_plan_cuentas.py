"""
Deja el plan de cuentas de la base igual al de datos/plan_cuentas.json (el plan que entrega la contadora).

Crea las cuentas que faltan, corrige nombre, tipo, naturaleza y descripción de las que cambiaron, y borra las que ya
no están en el plan, solo si nadie las usa (asientos, cajas y bancos, activos). Si alguna sobrante está en uso, no
cambia nada. Sin --aplicar solo muestra lo que haría.
"""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.contabilidad.models import CuentaContable
from apps.contabilidad.servicios import PLAN_CUENTAS, TIPOS_EXCEL


class Command(BaseCommand):
    help = "Sincroniza el plan de cuentas de la base con datos/plan_cuentas.json (sin --aplicar, solo lo muestra)."

    def add_arguments(self, parser):
        parser.add_argument("--aplicar", action="store_true", help="Guarda los cambios (por defecto solo los muestra).")

    @transaction.atomic
    def handle(self, aplicar, **opciones):
        plan = {}
        for f in json.loads(PLAN_CUENTAS.read_text(encoding="utf-8")):
            plan[f["codigo"]] = {"nombre": f["nombre"], "tipo": TIPOS_EXCEL[f["tipo"].upper()],
                                 "naturaleza": f["naturaleza"].upper(), "descripcion": f.get("descripcion", "")[:255]}
        actuales = {c.codigo: c for c in CuentaContable.objects.all()}

        sobrantes = [c for codigo, c in actuales.items() if codigo not in plan]
        en_uso = [c for c in sobrantes
                  if c.lineas.exists() or c.cuentas_financieras.exists() or c.activos.exists()]
        if en_uso:
            raise CommandError("No se cambió nada. Estas cuentas ya no están en el plan pero se usan: "
                               + ", ".join(str(c) for c in en_uso))

        creadas = cambiadas = 0
        for codigo, datos in plan.items():
            cuenta = actuales.get(codigo)
            if cuenta is None:
                self.stdout.write(f"  + {codigo} {datos['nombre']}")
                CuentaContable.objects.create(codigo=codigo, activa=True, **datos)
                creadas += 1
                continue
            diferencias = {k: v for k, v in datos.items() if getattr(cuenta, k) != v}
            if not cuenta.activa:
                diferencias["activa"] = True
            if diferencias:
                antes = cuenta.nombre
                for k, v in diferencias.items():
                    setattr(cuenta, k, v)
                cuenta.save(update_fields=list(diferencias))
                detalle = f"«{antes}» → «{cuenta.nombre}»" if "nombre" in diferencias else ", ".join(diferencias)
                self.stdout.write(f"  ~ {codigo} {detalle}")
                cambiadas += 1
        for c in sorted(sobrantes, key=lambda c: c.codigo, reverse=True):  # subcuentas antes que su grupo
            self.stdout.write(f"  - {c.codigo} {c.nombre}")
            c.delete()

        resumen = f"{creadas} nuevas, {cambiadas} corregidas, {len(sobrantes)} borradas; quedan {len(plan)} cuentas."
        if aplicar:
            self.stdout.write(self.style.SUCCESS("Plan de cuentas sincronizado: " + resumen))
        else:
            transaction.set_rollback(True)
            self.stdout.write(self.style.WARNING("Prueba, no se guardó nada: " + resumen + " Use --aplicar para guardar."))
