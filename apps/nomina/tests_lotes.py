"""
Nómina por lotes (diciembre de 2026): calculo.Precarga lee los datos de todos los empleados del mes de una vez.

El escenario cubre vendedores con cambio de sueldo y de esquema, ingreso a mitad de mes, salida, empleado sin sueldo
ni esquema, faltas de los tres estados, atrasos de todos los tramos (reglas v1 y v2), multas (una anulada), anticipos
y llamados de atención. Antes del cambio se comparó la foto completa (5 meses × 6 empleados, con y sin asistencia)
contra el cálculo anterior empleado por empleado: idéntica. Los valores de noviembre que se fijan abajo son los
que daba ese cálculo anterior.
"""
import dataclasses
from datetime import date
from decimal import Decimal as D

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.personal.models import (AsignacionComision, Cargo, Empleado, EsquemaComision, HistorialSalario,
                                  ObservacionEmpleado)

from . import calculo
from .models import MultaManual
from .tests_formulas import BaseRol

MESES = [(2026, 9), (2026, 10), (2026, 11), (2026, 12), (2027, 1)]


def _valor(v):
    if dataclasses.is_dataclass(v):
        return {k: _valor(x) for k, x in dataclasses.asdict(v).items()}
    if isinstance(v, (list, tuple)):
        return [_valor(x) for x in v]
    if hasattr(v, "_meta"):
        return f"{v._meta.label}#{v.pk}"
    return v if isinstance(v, (int, bool, str, type(None))) else str(v)


def foto(e):
    datos = {f.name: _valor(getattr(e, f.name)) for f in dataclasses.fields(e)}
    for nombre in dir(type(e)):
        if isinstance(getattr(type(e), nombre), property):
            datos["@" + nombre] = _valor(getattr(e, nombre))
    return datos


class NominaPorLotesTests(BaseRol):
    def setUp(self):
        paq = EsquemaComision.objects.get(nombre="Paquetería")
        asesor = Cargo.objects.get(nombre="Asesor de ventas")
        self.emps = [self.emp]
        # Vendedor con cambio de sueldo y de esquema a mitad de noviembre.
        b = self.crear_vendedor("1733333336", "450.00")
        HistorialSalario.objects.filter(empleado=b).update(vigente_hasta=date(2026, 11, 14))
        HistorialSalario.objects.create(empleado=b, salario_base=D("520.00"), vigente_desde=date(2026, 11, 15))
        AsignacionComision.objects.filter(empleado=b).update(vigente_hasta=date(2026, 10, 31))
        AsignacionComision.objects.create(empleado=b, esquema=paq, vigente_desde=date(2026, 11, 1))
        # Ingresa a mitad de noviembre; otro sin sueldo ni esquema; otro que sale en diciembre.
        c = self.crear_vendedor("0926687864", "400.00", ingreso=date(2026, 11, 17))
        d = Empleado.objects.create(identificacion="1710034073", nombres="Sin", apellidos="Sueldo", cargo=asesor,
                                    fecha_ingreso=date(2026, 1, 1))
        e = self.crear_vendedor("1710034081", "600.00")
        Empleado.objects.filter(pk=e.pk).update(fecha_salida=date(2026, 12, 15), estado="DESVINCULADO", motivo_salida="RENUNCIA")
        e.refresh_from_db()
        HistorialSalario.objects.create(empleado=self.encargado, salario_base=D("750.00"), vigente_desde=date(2026, 1, 1))
        self.emps += [b, c, d, e, self.encargado]

        # Ventas (octubre y noviembre).
        n = 0
        for emp, valores, mes in ((self.emp, ["1000", "1200.50"], (2026, 11)), (b, ["3500", "1800"], (2026, 11)),
                                  (b, ["900"], (2026, 10)), (c, ["1400"], (2026, 11)), (e, ["2500", "700"], (2026, 11)),
                                  (d, ["5000"], (2026, 11)), (self.emp, ["3100"], (2026, 12))):
            for v in valores:
                n += 1
                self.venta(emp, v, n, mes=mes)
        # Asistencia: faltas de los tres estados, atrasos de todos los tramos (v1 en octubre, v2 desde noviembre).
        for emp in (self.emp, b, c, e, self.encargado):
            for mes in (9, 10, 11, 12):
                base = 1 if emp != c else 18
                self.novedad(emp, date(2026, mes, base + 1), "AUSENCIA")
                self.novedad(emp, date(2026, mes, base + 2), "AUSENCIA", "JUSTIFICADA")
                self.novedad(emp, date(2026, mes, base + 3), "AUSENCIA", "PENDIENTE")
                for i, minutos in enumerate((1, 5, 9, 10, 15, 29, 30, 45)):
                    estado = ("NO_JUSTIFICADA", "PENDIENTE", "JUSTIFICADA")[i % 3]
                    self.novedad(emp, date(2026, mes, base + 4 + i), "ATRASO", estado, minutos=minutos)
        # Multas manuales (una anulada) y anticipos.
        for emp, mes, valor, dia in ((self.emp, 11, "15", 20), (b, 11, "7.5", 20), (e, 12, "20", 12), (self.encargado, 10, "3", 20)):
            MultaManual.objects.create(empleado=emp, fecha=date(2026, mes, dia), concepto="Uniforme", valor=D(valor),
                                       registrada_por=self.admin)
        anulada = MultaManual.objects.create(empleado=self.emp, fecha=date(2026, 11, 21), concepto="Error", valor=D("99"))
        try:
            MultaManual.objects.filter(pk=anulada.pk).update(anulada=True, motivo_anulacion="Duplicada",
                                                             anulada_por=self.admin, anulada_en=timezone.now())
        except Exception:  # noqa: BLE001
            pass
        for emp, valor, mes in ((self.emp, "50", 11), (b, "80", 11), (b, "20", 12), (e, "100", 12)):
            self.anticipo(emp, valor, 2026, mes)
        # Llamados de atención registrados a mano.
        for emp in (self.emp, self.emp, b):
            ObservacionEmpleado.objects.create(empleado=emp, tipo="LLAMADO_ATENCION", texto="Llamado", autor=self.admin)

    def _tomar_foto(self):
        """Cada rol de la nómina por lotes debe ser idéntico al cálculo de ese empleado por separado."""
        for anio, mes in MESES:
            por_lotes = {r.empleado.pk: foto(r) for r in calculo.nomina_del_mes(anio, mes).roles}
            for pk, datos in por_lotes.items():
                empleado = next(e for e in self.emps if e.pk == pk)
                self.assertEqual(datos, foto(calculo.estimar_mes(empleado, anio, mes)), f"{empleado} {anio}-{mes}")
            self.assertTrue(por_lotes or (anio, mes) == (2027, 1))

    def test_por_lotes_igual_al_calculo_individual(self):
        self._tomar_foto()
        with override_settings(ASISTENCIA_ACTIVA=False):
            self._tomar_foto()

    def test_valores_de_noviembre_del_calculo_anterior(self):
        resumen = calculo.nomina_del_mes(2026, 11)
        roles = {r.empleado.identificacion: r for r in resumen.roles}
        esperado = {  # identificación: (neto, comisión, descuentos, ajuste del tope, días, llamados, anticipos)
            "1710034065": ("281.67", "242.06", "68.33", "136.00", 26, 6, "50.00"),
            "1733333336": ("363.17", "795.00", "76.83", "172.00", 26, 6, "80.00"),
            "0926687864": ("133.34", "154.00", "53.33", "136.00", 10, 6, "0.00"),
            "1710034073": ("0.00", "0.00", "0.00", "0.00", 30, 0, "0.00"),
            "1710034081": ("520.00", "480.00", "80.00", "196.00", 26, 6, "0.00"),
            "0926687856": ("650.00", "0.00", "100.00", "241.00", 26, 6, "0.00"),
        }
        for ident, (neto, com, desc, tope, dias, llamados, anticipos) in esperado.items():
            r = roles[ident]
            self.assertEqual((r.neto, r.comision, r.total_descuentos, r.ajuste_tope, r.dias_trabajados, r.llamados_ventana,
                              r.total_anticipos), (D(neto), D(com), D(desc), D(tope), dias, llamados, D(anticipos)), ident)
        self.assertEqual((resumen.total_neto, resumen.total_comisiones, resumen.total_descuentos, resumen.total_anticipos,
                          resumen.pendientes), (D("1948.18"), D("1671.06"), D("378.49"), D("130.00"), 25))

    def test_las_consultas_no_crecen_con_los_empleados(self):
        def consultas():
            with CaptureQueriesContext(connection) as c:
                calculo.nomina_del_mes(2026, 11)
            return len(c)

        antes = consultas()
        for i, cedula in enumerate(("1710034099", "1710034107", "1710034115", "1710034123", "1710034131")):
            emp = self.crear_vendedor(cedula, "410.00")
            self.novedad(emp, date(2026, 11, 3 + i), "ATRASO", minutos=12)
            self.venta(emp, "2000", 100 + i)
        self.assertEqual(consultas(), antes)
        self.assertLessEqual(antes, 12)
