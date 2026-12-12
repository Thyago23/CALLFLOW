"""Contabilidad de Multivisas y T&T: rol Contador, caja y bancos, libro diario, balance, leads y clientes."""
import tempfile
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.core.cuentas import rol_para_cargo
from apps.core.models import Rol, Usuario
from apps.core.modulos import modulos_de

from . import servicios
from .empresa import CLAVE_SESION
from .forms import ruc_valido
from .models import (ActivoFijo, Asiento, Cliente, CuentaContable, CuentaFinanciera, Empresa, Lead, LineaAsiento,
                     MovimientoFinanciero, Proveedor)

Tipo = MovimientoFinanciero.Tipo
HOY = date.today()


class BaseContabilidad(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("inicializar_datos", verbosity=0)
        cls.contadora = Usuario.objects.create_user("ana.contadora", None, "x", rol=Rol.CONTADOR)
        cls.admin = Usuario.objects.create_user("gabo.admin", None, "x", rol=Rol.ADMINISTRADOR)
        cls.vendedor = Usuario.objects.create_user("vera.ventas", None, "x", rol=Rol.VENDEDOR)
        cls.multivisas = Empresa.objects.get(codigo="MULTIVISAS")
        cls.tyt = Empresa.objects.get(codigo="TYT")
        cls.c = {c.codigo: c for c in CuentaContable.objects.all()}

    def caja(self, empresa=None, saldo=D("100"), nombre="Caja general", tipo=CuentaFinanciera.Tipo.CAJA, fecha=None):
        cuenta = "1.1.01.01" if tipo == CuentaFinanciera.Tipo.CAJA else "1.1.02.01"
        return CuentaFinanciera.objects.create(
            empresa=empresa or self.multivisas, nombre=nombre, tipo=tipo, banco="" if tipo == "CAJA" else "Pichincha",
            cuenta_contable=self.c[cuenta], saldo_inicial=saldo, fecha_saldo_inicial=fecha or HOY - timedelta(days=30))

    def mov(self, cuenta, tipo, valor, **extra):
        """Contrapartida por defecto: un ingreso por servicios si entra, servicios básicos si sale."""
        contrapartida = extra.pop("contrapartida", "4.1.01.02" if tipo in MovimientoFinanciero.ENTRADAS else "6.1.07")
        return servicios.registrar_movimiento(self.contadora, cuenta=cuenta, fecha=extra.pop("fecha", HOY), tipo=tipo,
                                              concepto=extra.pop("concepto", "Prueba"), valor=D(valor),
                                              contrapartida=self.c[contrapartida], **extra)

    def asiento(self, empresa=None, lineas=(("1.1.01.01", "50", "0"), ("4.1.01.02", "0", "50")), **extra):
        a = Asiento(empresa=empresa or self.multivisas, fecha=extra.pop("fecha", HOY), concepto="Cobro de trámite", **extra)
        return servicios.guardar_borrador(a, [{"cuenta": self.c[cod], "debe": D(d), "haber": D(h)} for cod, d, h in lineas],
                                          self.contadora)

    def cliente(self, empresa=None, identificacion="1710034065", **extra):
        return servicios.guardar_con_codigo(Cliente(empresa=empresa or self.multivisas, nombres="María Pérez",
                                                    identificacion=identificacion, **extra), "CLI")


# --------------------------------------------------------------------------- rol
class RolContadorTests(BaseContabilidad):
    def test_cargo_contador_recibe_el_rol(self):
        self.assertEqual(rol_para_cargo("Contador"), Rol.CONTADOR)
        self.assertEqual(rol_para_cargo("Contadora administrativa"), Rol.CONTADOR)
        self.assertEqual(rol_para_cargo("Asistente contable"), Rol.CONTADOR)
        self.assertEqual(rol_para_cargo("Administrador"), Rol.ADMINISTRADOR)

    def test_modulos_del_contador(self):
        claves = {m.clave for m in modulos_de(self.contadora)}
        self.assertTrue({"contabilidad", "facturacion", "crm", "nomina", "personal", "agenda", "reportes", "soporte"} <= claves)
        self.assertFalse(claves & {"ventas", "cierre", "tablero", "chips", "breaks", "ti", "mensajes", "inventario"})

    def test_permisos_del_contador(self):
        self.assertTrue(self.contadora.has_perm("nomina.add_movimientocajachica"))
        self.assertTrue(self.contadora.has_perm("personal.view_empleado"))
        self.assertFalse(self.contadora.has_perm("personal.change_empleado"))  # salarios: solo consulta
        self.assertFalse(self.contadora.has_perm("nomina.delete_periodonomina"))
        self.assertFalse(self.contadora.has_perm("ventas.view_formulariodami"))
        # El administrador consulta la contabilidad; no la registra.
        self.assertTrue(self.admin.has_perm("contabilidad.view_asiento"))
        self.assertFalse(self.admin.has_perm("contabilidad.add_asiento"))

    def test_reportes_de_nomina_y_no_los_de_ventas(self):
        from apps.reportes.models import TipoReporte

        del_contador = set(TipoReporte.objects.filter(roles_permitidos__contains=[Rol.CONTADOR]).values_list("codigo", flat=True))
        self.assertEqual(del_contador, {"NOMINA_RESUMEN", "NOMINA_COMISIONES", "NOMINA_ROL_PAGO"})

    def test_vendedor_no_entra(self):
        self.client.force_login(self.vendedor)
        for nombre in ("contabilidad:inicio", "contabilidad:diario", "crm:leads", "crm:clientes"):
            self.assertEqual(self.client.get(reverse(nombre)).status_code, 403, nombre)


# --------------------------------------------------------------------------- plan de cuentas
class PlanCuentasTests(BaseContabilidad):
    def test_plan_del_excel_cargado_y_carga_idempotente(self):
        self.assertEqual(CuentaContable.objects.count(), 107)
        self.assertEqual(servicios.cargar_plan_cuentas(), 0)
        caja = self.c["1.1.01.01"]
        self.assertEqual((caja.nombre, caja.tipo, caja.naturaleza), ("Caja general", "ACTIVO", "DEUDORA"))
        self.assertEqual(self.c["5.1.01"].tipo, "COSTO")

    def test_solo_las_cuentas_hoja_son_de_movimiento(self):
        de_movimiento = set(servicios.cuentas_de_movimiento().values_list("codigo", flat=True))
        self.assertIn("1.1.01.01", de_movimiento)
        self.assertIn("6.1.01", de_movimiento)
        self.assertNotIn("1.1.01", de_movimiento)
        self.assertNotIn("1", de_movimiento)
        self.assertFalse(self.c["1.1"].es_de_movimiento)

    def test_nueva_subcuenta_exige_grupo_existente(self):
        self.client.force_login(self.contadora)
        r = self.client.post(reverse("contabilidad:cuenta_crear"), {
            "codigo": "9.9.9", "nombre": "X", "tipo": "INGRESO", "naturaleza": "ACREEDORA"})
        self.assertIn("No existe la cuenta de grupo", r.context["form"].errors["codigo"][0])
        r = self.client.post(reverse("contabilidad:cuenta_crear"), {
            "codigo": "4.1.01.08", "nombre": "Ingresos por paquetes turísticos", "tipo": "INGRESO",
            "naturaleza": "ACREEDORA", "activa": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("4.1.01", set(servicios.cuentas_de_movimiento().values_list("codigo", flat=True)))

    def test_sincronizar_plan_con_el_json(self):
        import io
        sobrante = CuentaContable.objects.create(codigo="6.1.99", nombre="Sobrante", tipo="GASTO", naturaleza="DEUDORA")
        CuentaContable.objects.filter(codigo="6.1.03").update(nombre="Nombre viejo")
        CuentaContable.objects.filter(codigo="6.4.02").delete()
        salida = io.StringIO()
        call_command("sincronizar_plan_cuentas", stdout=salida)  # prueba: no guarda
        self.assertIn("1 nuevas, 1 corregidas, 1 borradas", salida.getvalue())
        self.assertTrue(CuentaContable.objects.filter(pk=sobrante.pk).exists())
        call_command("sincronizar_plan_cuentas", "--aplicar", stdout=io.StringIO())
        self.assertFalse(CuentaContable.objects.filter(pk=sobrante.pk).exists())
        self.assertEqual(CuentaContable.objects.get(codigo="6.1.03").nombre, "Arriendo de oficina")
        self.assertEqual(CuentaContable.objects.count(), 107)

    def test_sincronizar_no_borra_una_cuenta_en_uso(self):
        from django.core.management.base import CommandError
        usada = CuentaContable.objects.create(codigo="6.1.99", nombre="Usada", tipo="GASTO", naturaleza="DEUDORA")
        self.c["6.1.99"] = usada
        self.asiento(lineas=(("6.1.99", "5", "0"), ("1.1.01.01", "0", "5")))
        with self.assertRaisesMessage(CommandError, "6.1.99 Usada"):
            call_command("sincronizar_plan_cuentas", "--aplicar")
        self.assertTrue(CuentaContable.objects.filter(pk=usada.pk).exists())


# --------------------------------------------------------------------------- caja y bancos
class CajaBancosTests(BaseContabilidad):
    def test_saldo_con_ingresos_y_egresos(self):
        caja = self.caja()
        self.mov(caja, Tipo.INGRESO, "50")
        self.mov(caja, Tipo.EGRESO, "30")
        self.assertEqual(servicios.saldo(caja), D("120"))
        anterior, filas, final = servicios.estado_de_cuenta(caja)
        self.assertEqual((anterior, [f.saldo for f in filas], final), (D("100"), [D("150"), D("120")], D("120")))

    def test_la_caja_no_queda_en_negativo(self):
        caja = self.caja(saldo=D("10"))
        with self.assertRaisesMessage(ValidationError, "Saldo insuficiente"):
            self.mov(caja, Tipo.EGRESO, "10.01")
        # Ni saltándose la aplicación: lo impide la base.
        with self.assertRaisesMessage(DatabaseError, "Saldo insuficiente"), transaction.atomic():
            MovimientoFinanciero.objects.create(cuenta=caja, fecha=HOY, tipo=Tipo.EGRESO, concepto="x", valor=D("11"))

    def test_el_banco_si_puede_quedar_en_sobregiro(self):
        banco = self.caja(saldo=D("0"), nombre="Pichincha", tipo=CuentaFinanciera.Tipo.CORRIENTE)
        self.mov(banco, Tipo.TRANSFERENCIA_ENVIADA, "20")
        self.assertEqual(servicios.saldo(banco), D("-20"))

    def test_movimiento_no_se_edita_ni_se_borra(self):
        m = self.mov(self.caja(), Tipo.INGRESO, "50")
        with self.assertRaisesMessage(DatabaseError, "no se modifican"), transaction.atomic():
            MovimientoFinanciero.objects.filter(pk=m.pk).update(valor=D("60"))
        with self.assertRaisesMessage(DatabaseError, "no se borran"), transaction.atomic():
            MovimientoFinanciero.objects.filter(pk=m.pk).delete()

    def test_fecha_anterior_al_saldo_inicial_y_fecha_futura(self):
        caja = self.caja(fecha=HOY - timedelta(days=5))
        with self.assertRaisesMessage(ValidationError, "anterior al saldo inicial"):
            self.mov(caja, Tipo.INGRESO, "5", fecha=HOY - timedelta(days=6))
        with self.assertRaises(ValidationError):
            self.mov(caja, Tipo.INGRESO, "5", fecha=HOY + timedelta(days=1))

    def test_anular_y_no_dejar_la_caja_en_negativo(self):
        caja = self.caja(saldo=D("0"))
        ingreso = self.mov(caja, Tipo.INGRESO, "50")
        self.mov(caja, Tipo.EGRESO, "40")
        with self.assertRaisesMessage(ValidationError, "quedaría en negativo"):
            servicios.anular_movimiento(self.contadora, ingreso, "Error de digitación")
        with self.assertRaisesMessage(ValidationError, "motivo"):
            servicios.anular_movimiento(self.contadora, ingreso, "  ")
        egreso = caja.movimientos.get(tipo=Tipo.EGRESO)
        servicios.anular_movimiento(self.contadora, egreso, "Duplicado")
        self.assertEqual(servicios.saldo(caja), D("50"))
        with self.assertRaisesMessage(DatabaseError, "anulado"), transaction.atomic():
            MovimientoFinanciero.objects.filter(pk=egreso.pk).update(anulado=False)

    def test_traspaso_de_caja_a_banco(self):
        caja = self.caja()
        banco = self.caja(saldo=D("0"), nombre="Pichincha", tipo=CuentaFinanciera.Tipo.CORRIENTE)
        salida = servicios.registrar_traspaso(self.contadora, origen=caja, destino=banco, fecha=HOY, valor=D("80"),
                                              concepto="Depósito de la caja", referencia="P-1")
        self.assertEqual((servicios.saldo(caja), servicios.saldo(banco)), (D("20"), D("80")))
        self.assertEqual(salida.contraparte.cuenta, banco)
        self.assertEqual(salida.traspaso.contraparte, salida)
        with self.assertRaisesMessage(ValidationError, "Saldo insuficiente"):
            servicios.registrar_traspaso(self.contadora, origen=caja, destino=banco, fecha=HOY, valor=D("21"), concepto="x")
        # Se anula entero: los dos lados.
        servicios.anular_movimiento(self.contadora, salida.traspaso, "Papeleta equivocada")
        self.assertEqual((servicios.saldo(caja), servicios.saldo(banco)), (D("100"), D("0")))
        self.assertTrue(MovimientoFinanciero.objects.get(pk=salida.pk).anulado)

    def test_traspaso_entre_empresas_no(self):
        caja_tyt = self.caja(empresa=self.tyt)
        with self.assertRaisesMessage(ValidationError, "misma empresa"):
            servicios.registrar_traspaso(self.contadora, origen=self.caja(), destino=caja_tyt, fecha=HOY, valor=D("1"),
                                         concepto="x")

    def test_anular_solo_un_lado_del_traspaso_lo_impide_la_base(self):
        caja = self.caja()
        banco = self.caja(saldo=D("0"), nombre="Pichincha", tipo=CuentaFinanciera.Tipo.CORRIENTE)
        salida = servicios.registrar_traspaso(self.contadora, origen=caja, destino=banco, fecha=HOY, valor=D("10"), concepto="x")
        with self.assertRaisesMessage(DatabaseError, "dos lados"), transaction.atomic():
            servicios._anular_uno(salida, self.contadora, "solo uno")
            with transaction.get_connection().cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    def test_conciliar(self):
        banco = self.caja(saldo=D("0"), nombre="Pichincha", tipo=CuentaFinanciera.Tipo.CORRIENTE)
        m = self.mov(banco, Tipo.DEPOSITO, "25", referencia="DEP-9")
        servicios.conciliar(m, True)
        m.refresh_from_db()
        self.assertTrue(m.conciliado)
        self.assertEqual(m.conciliado_en, timezone.localdate())
        with self.assertRaisesMessage(ValidationError, "conciliado"):
            servicios.anular_movimiento(self.contadora, m, "x")
        servicios.conciliar(m, False)
        servicios.anular_movimiento(self.contadora, m, "x")

    def test_cliente_de_otra_empresa_no(self):
        cliente_tyt = self.cliente(empresa=self.tyt)
        with self.assertRaisesMessage(ValidationError, "otra empresa"):
            self.mov(self.caja(), Tipo.INGRESO, "5", cliente=cliente_tyt)

    def test_saldo_inicial_fijo_cuando_hay_movimientos(self):
        caja = self.caja()
        self.mov(caja, Tipo.INGRESO, "1")
        with self.assertRaisesMessage(DatabaseError, "ya tiene movimientos"), transaction.atomic():
            CuentaFinanciera.objects.filter(pk=caja.pk).update(saldo_inicial=D("5"))

    def test_caja_ligada_a_cuenta_de_grupo_no(self):
        with self.assertRaisesMessage(DatabaseError, "cuenta de movimiento del activo"), transaction.atomic():
            CuentaFinanciera.objects.create(empresa=self.multivisas, nombre="X", cuenta_contable=self.c["1.1.01"],
                                            fecha_saldo_inicial=HOY)


# --------------------------------------------------------------------------- libro diario
class LibroDiarioTests(BaseContabilidad):
    def test_numeracion_correlativa_por_empresa(self):
        a1 = servicios.contabilizar(self.asiento(), self.contadora)
        a2 = servicios.contabilizar(self.asiento(), self.contadora)
        b1 = servicios.contabilizar(self.asiento(empresa=self.tyt), self.contadora)
        self.assertEqual((a1.numero, a2.numero, b1.numero), (1, 2, 1))
        borrador = self.asiento()
        self.assertIsNone(borrador.numero)

    def test_no_contabiliza_si_no_cuadra(self):
        a = self.asiento(lineas=(("1.1.01.01", "50", "0"), ("4.1.01.02", "0", "40")))
        with self.assertRaisesMessage(ValidationError, "no cuadra"):
            servicios.contabilizar(a, self.contadora)
        # Ni saltándose la aplicación.
        with self.assertRaisesMessage(DatabaseError, "no cuadra"), transaction.atomic():
            Asiento.objects.filter(pk=a.pk).update(estado="CONTABILIZADO", numero=99, contabilizado_en=timezone.now())

    def test_no_contabiliza_con_cuenta_de_grupo(self):
        a = self.asiento(lineas=(("1.1.01", "50", "0"), ("4.1.01.02", "0", "50")))
        with self.assertRaisesMessage(ValidationError, "no admite movimientos"):
            servicios.contabilizar(a, self.contadora)

    def test_linea_va_al_debe_o_al_haber(self):
        with self.assertRaises(ValidationError):
            self.asiento(lineas=(("1.1.01.01", "50", "50"), ("4.1.01.02", "0", "0")))

    def test_contabilizado_no_cambia_y_se_anula(self):
        a = servicios.contabilizar(self.asiento(), self.contadora)
        with self.assertRaisesMessage(DatabaseError, "solo se puede anular"), transaction.atomic():
            Asiento.objects.filter(pk=a.pk).update(concepto="Otro")
        with self.assertRaisesMessage(DatabaseError, "borrador"), transaction.atomic():
            LineaAsiento.objects.filter(asiento=a).update(debe=D("1"))
        with self.assertRaisesMessage(ValidationError, "contabilizado"):
            servicios.guardar_borrador(a, [], self.contadora)
        with self.assertRaisesMessage(ValidationError, "Solo se borran"):
            servicios.borrar_borrador(a)
        servicios.anular_asiento(a, self.contadora, "Registrado dos veces")
        a.refresh_from_db()
        self.assertEqual((a.estado, a.numero), ("ANULADO", 1))

    def test_borrador_se_corrige_y_se_borra(self):
        a = self.asiento()
        servicios.guardar_borrador(a, [{"cuenta": self.c["1.1.01.01"], "debe": D("70"), "haber": D("0")},
                                       {"cuenta": self.c["4.1.01.02"], "debe": D("0"), "haber": D("70")}], self.contadora)
        self.assertEqual(servicios.totales(a), (D("70"), D("70")))
        servicios.borrar_borrador(a)
        self.assertFalse(Asiento.objects.filter(pk=a.pk).exists())

    def test_una_sola_apertura_por_empresa(self):
        self.asiento(tipo=Asiento.Tipo.APERTURA)
        with self.assertRaisesMessage(ValidationError, "ya tiene su asiento de apertura"):
            self.asiento(tipo=Asiento.Tipo.APERTURA)
        self.asiento(empresa=self.tyt, tipo=Asiento.Tipo.APERTURA)  # la otra empresa tiene la suya

    def test_balance_por_empresa_con_grupos(self):
        servicios.contabilizar(self.asiento(tipo=Asiento.Tipo.APERTURA, fecha=HOY - timedelta(days=10), lineas=(
            ("1.1.01.01", "500", "0"), ("1.1.02.01", "1500", "0"), ("3.1", "0", "2000"))), self.contadora)
        servicios.contabilizar(self.asiento(lineas=(("1.1.02.01", "300", "0"), ("4.1.01.02", "0", "300"))), self.contadora)
        servicios.contabilizar(self.asiento(empresa=self.tyt, lineas=(("1.1.01.01", "9", "0"), ("4.2.02", "0", "9"))),
                               self.contadora)
        anulado = servicios.contabilizar(self.asiento(), self.contadora)
        servicios.anular_asiento(anulado, self.contadora, "x")
        self.asiento(lineas=(("1.1.01.01", "1000", "0"), ("4.1.01.02", "0", "1000")))  # borrador: no cuenta

        filas, debe, haber = servicios.balance_comprobacion(self.multivisas)
        por_codigo = {f.cuenta.codigo: f for f in filas}
        self.assertEqual((debe, haber), (D("2300"), D("2300")))
        self.assertEqual(por_codigo["1.1.02.01"].saldo_deudor, D("1800"))
        self.assertEqual(por_codigo["1"].debe, D("2300"))  # el grupo suma sus subcuentas
        self.assertEqual(por_codigo["1.1.01"].saldo_deudor, D("500"))
        self.assertEqual(por_codigo["3.1"].saldo_acreedor, D("2000"))
        self.assertNotIn("4.2.02", por_codigo)  # es de T&T
        # Rango de fechas: sin la apertura.
        _, debe, _ = servicios.balance_comprobacion(self.multivisas, desde=HOY - timedelta(days=1))
        self.assertEqual(debe, D("300"))

    def test_libro_mayor_segun_naturaleza(self):
        servicios.contabilizar(self.asiento(lineas=(("1.1.01.01", "50", "0"), ("4.1.01.02", "0", "50"))), self.contadora)
        servicios.contabilizar(self.asiento(lineas=(("6.1.07", "20", "0"), ("1.1.01.01", "0", "20"))), self.contadora)
        _, filas, final = servicios.libro_mayor(self.multivisas, self.c["1.1.01"], None, None)
        self.assertEqual(([s for _, s in filas], final), ([D("50"), D("30")], D("30")))
        _, _, ingreso = servicios.libro_mayor(self.multivisas, self.c["4.1.01.02"], None, None)
        self.assertEqual(ingreso, D("50"))  # acreedora: el haber suma

    def test_lo_contabilizado_en_el_diario_pasa_solo_al_mayor(self):
        borrador = self.asiento(lineas=(("1.1.01.02", "60", "0"), ("4.1.01.02", "0", "60")))
        self.assertEqual(servicios.libro_mayor_general(self.multivisas), [])  # el borrador todavía no
        servicios.contabilizar(borrador, self.contadora)
        servicios.contabilizar(self.asiento(lineas=(("6.1.07", "31", "0"), ("1.1.01.02", "0", "31"))), self.contadora)
        servicios.contabilizar(self.asiento(empresa=self.tyt, lineas=(("1.1.01.02", "9", "0"), ("4.2.02", "0", "9"))),
                               self.contadora)
        tarjetas = {t.cuenta.codigo: t for t in servicios.libro_mayor_general(self.multivisas)}
        self.assertEqual(list(tarjetas), ["1.1.01.02", "4.1.01.02", "6.1.07"])  # en orden del plan, solo Multivisas
        t = tarjetas["1.1.01.02"]
        self.assertEqual(([s for _, s in t.filas], t.debe, t.haber, t.final), ([D("60"), D("29")], D("60"), D("31"), D("29")))
        self.assertEqual(tarjetas["4.1.01.02"].final, D("60"))  # acreedora
        self.assertEqual([c.codigo for c in servicios.cuentas_del_asiento(borrador)], ["1.1.01.02", "4.1.01.02"])
        # Anulado: sale del mayor.
        servicios.anular_asiento(Asiento.objects.get(pk=borrador.pk), self.contadora, "Duplicado")
        self.assertEqual(servicios.libro_mayor_general(self.multivisas)[0].final, D("-31"))

    def test_mayor_general_con_saldo_anterior(self):
        servicios.contabilizar(self.asiento(fecha=HOY - timedelta(days=5), lineas=(
            ("1.1.01.01", "100", "0"), ("4.1.01.02", "0", "100"))), self.contadora)
        servicios.contabilizar(self.asiento(lineas=(("6.1.07", "40", "0"), ("1.1.01.01", "0", "40"))), self.contadora)
        tarjetas = {t.cuenta.codigo: t for t in servicios.libro_mayor_general(self.multivisas, desde=HOY - timedelta(days=1))}
        caja = tarjetas["1.1.01.01"]
        self.assertEqual((caja.anterior, len(caja.filas), caja.final), (D("100"), 1, D("60")))
        self.assertEqual((tarjetas["4.1.01.02"].anterior, tarjetas["4.1.01.02"].filas), (D("100"), []))  # trae saldo


# --------------------------------------------------------------------------- leads y clientes
class CrmTests(BaseContabilidad):
    def lead(self, **extra):
        return Lead.objects.create(empresa=self.multivisas, nombres="Luis Mora", telefono="0991234567", **extra)

    def test_convertir_lead_en_cliente(self):
        lead = self.lead(interes=Lead.Interes.PAQUETE)
        cliente = servicios.convertir_lead(lead, Cliente(nombres="Luis Mora", identificacion="1710034065",
                                                         linea="PAQUETES"), self.contadora)
        lead.refresh_from_db()
        self.assertEqual((lead.estado, lead.cliente, cliente.codigo, cliente.empresa), ("CONVERTIDO", cliente, "CLI-0001",
                                                                                         self.multivisas))
        self.assertEqual(lead.seguimientos.get().estado, "CONVERTIDO")
        with self.assertRaisesMessage(ValidationError, "cerrado"):
            servicios.convertir_lead(lead, Cliente(nombres="x", identificacion="0102030405"), self.contadora)

    def test_seguimiento_y_perdida_con_motivo(self):
        lead = self.lead()
        servicios.registrar_seguimiento(lead, self.contadora, "Se envió requisitos", Lead.Estado.CONTACTADO,
                                        HOY + timedelta(days=2))
        self.assertEqual((lead.estado, lead.proximo_contacto), ("CONTACTADO", HOY + timedelta(days=2)))
        with self.assertRaises(ValidationError):
            servicios.registrar_seguimiento(lead, self.contadora, "No contesta", Lead.Estado.PERDIDO)
        servicios.registrar_seguimiento(lead, self.contadora, "No contesta", Lead.Estado.PERDIDO, motivo_perdida="Sin respuesta")
        self.assertEqual((lead.estado, lead.proximo_contacto), ("PERDIDO", None))
        with self.assertRaisesMessage(DatabaseError, "no se modifica"), transaction.atomic():
            lead.seguimientos.update(nota="otra")

    def test_codigos_e_identificacion_por_empresa(self):
        a = self.cliente()
        b = self.cliente(empresa=self.tyt)  # la misma persona puede ser cliente de las dos empresas
        self.assertEqual((a.codigo, b.codigo), ("CLI-0001", "CLI-0001"))
        with self.assertRaisesMessage(ValidationError, "identificación"):
            self.cliente()
        p = servicios.guardar_con_codigo(Proveedor(empresa=self.multivisas, nombre="Avianca"), "PRV")
        self.assertEqual(p.codigo, "PRV-0001")

    def test_ruc(self):
        self.assertTrue(ruc_valido("1710034065001"))  # persona natural
        self.assertTrue(ruc_valido("1790016919001"))  # sociedad (tercer dígito 9)
        self.assertTrue(ruc_valido("1760001550001"))  # entidad pública (tercer dígito 6)
        self.assertFalse(ruc_valido("1710034065000"))
        self.assertFalse(ruc_valido("9910034065001"))
        self.assertFalse(ruc_valido("17100340650"))



class CrmPantallasTests(BaseContabilidad):
    """Auditoría (diciembre de 2026): el CRM desde sus pantallas (leads, clientes, proveedores), filtros y empresas."""

    def setUp(self):
        self.client.force_login(self.contadora)

    def lead(self, empresa=None, **extra):
        datos = {"nombres": "Luis Mora", "telefono": "0991234567"} | extra
        return Lead.objects.create(empresa=empresa or self.multivisas, **datos)

    def datos_formulario(self, url):
        """Lo que el navegador enviaría sin tocar nada (incluye la huella de concurrencia)."""
        datos = {}
        for campo in self.client.get(url).context["form"]:
            valor = campo.value()
            if valor in (None, False):
                continue
            datos[campo.name] = "on" if valor is True else valor
        return datos

    def nombres(self, url, **params):
        return [lead.nombres for lead in self.client.get(url, params).context["leads"]]

    # ------------------------------------------------------------------ leads
    def test_crear_lead_desde_la_pantalla(self):
        url = reverse("crm:lead_crear")
        respuesta = self.client.post(url, {"nombres": "  Carla   Ruiz ", "telefono": "0987654321", "interes": "PAQUETE",
                                           "origen": "INSTAGRAM", "detalle": "Cancún"})
        lead = Lead.objects.get()
        self.assertRedirects(respuesta, reverse("crm:lead_detalle", args=[lead.pk]))
        self.assertEqual((lead.nombres, lead.empresa, lead.registrado_por, lead.estado),
                         ("Carla Ruiz", self.multivisas, self.contadora, "NUEVO"))
        # Sin teléfono ni correo no se puede contactar: no se guarda.
        respuesta = self.client.post(url, {"nombres": "Sin contacto", "interes": "VISA", "origen": "WEB"})
        self.assertContains(respuesta, "Indique un teléfono o un correo")
        self.assertEqual(Lead.objects.count(), 1)

    def test_filtros_de_la_lista_de_leads(self):
        url = reverse("crm:leads")
        self.lead(nombres="Abierto visa", proximo_contacto=HOY + timedelta(days=3))
        self.lead(nombres="Vencido", proximo_contacto=HOY - timedelta(days=1), interes="PAQUETE")
        self.lead(nombres="Mío", correo="mio@x.ec", responsable=self.contadora, origen="FACEBOOK")
        self.lead(nombres="Perdido", estado="PERDIDO", motivo_perdida="Sin presupuesto")
        self.lead(empresa=self.tyt, nombres="De T&T")
        self.assertEqual(set(self.nombres(url)), {"Abierto visa", "Vencido", "Mío"})
        self.assertEqual(self.nombres(url, estado="vencidos"), ["Vencido"])
        self.assertEqual(self.nombres(url, estado="PERDIDO"), ["Perdido"])
        self.assertEqual(set(self.nombres(url, estado="todos")), {"Abierto visa", "Vencido", "Mío", "Perdido"})
        self.assertEqual(self.nombres(url, interes="PAQUETE"), ["Vencido"])
        self.assertEqual(self.nombres(url, origen="FACEBOOK"), ["Mío"])
        self.assertEqual(self.nombres(url, mios="1"), ["Mío"])
        self.assertEqual(self.nombres(url, q="mio@x"), ["Mío"])
        # Abiertos: primero el contacto más cercano.
        self.assertEqual(self.nombres(url)[:2], ["Vencido", "Abierto visa"])
        pagina = self.client.get(url)
        self.assertEqual((pagina.context["conteo"]["NUEVO"], pagina.context["conteo"]["PERDIDO"], pagina.context["vencidos"]),
                         (3, 1, 1))
        # Valores desconocidos en los filtros se ignoran.
        self.assertEqual(len(self.nombres(url, interes="X", origen="Y")), 3)

    def test_editar_lead_y_no_editar_cerrado(self):
        lead = self.lead()
        url = reverse("crm:lead_editar", args=[lead.pk])
        datos = self.datos_formulario(url) | {"detalle": "Visa de Estados Unidos"}
        self.assertRedirects(self.client.post(url, datos), reverse("crm:lead_detalle", args=[lead.pk]))
        lead.refresh_from_db()
        self.assertEqual(lead.detalle, "Visa de Estados Unidos")
        # Si otra persona lo cambió mientras tanto, no se pisa su cambio.
        datos = self.datos_formulario(url) | {"notas": "Mi cambio"}
        Lead.objects.filter(pk=lead.pk).update(notas="Cambio de otra persona")
        self.assertEqual(self.client.post(url, datos).status_code, 200)
        lead.refresh_from_db()
        self.assertEqual(lead.notas, "Cambio de otra persona")
        Lead.objects.filter(pk=lead.pk).update(estado="PERDIDO", motivo_perdida="No contesta")
        self.assertRedirects(self.client.get(url), reverse("crm:lead_detalle", args=[lead.pk]))

    def test_seguimiento_desde_la_pantalla(self):
        lead = self.lead()
        url = reverse("crm:lead_seguimiento", args=[lead.pk])
        detalle = reverse("crm:lead_detalle", args=[lead.pk])
        self.assertEqual(self.client.get(detalle).context["form"].initial["estado"], "CONTACTADO")
        manana = HOY + timedelta(days=1)
        self.assertRedirects(self.client.post(url, {"nota": "Se enviaron requisitos", "estado": "SEGUIMIENTO",
                                                    "proximo_contacto": manana.isoformat()}), detalle)
        lead.refresh_from_db()
        self.assertEqual((lead.estado, lead.proximo_contacto), ("SEGUIMIENTO", manana))
        # Perdido sin motivo: se explica en el formulario.
        self.assertContains(self.client.post(url, {"nota": "No contesta", "estado": "PERDIDO"}), "Indique por qué se perdió")
        # «Convertido» no es una opción del seguimiento (se usa «Convertir en cliente»).
        self.client.post(url, {"nota": "x", "estado": "CONVERTIDO"})
        lead.refresh_from_db()
        self.assertEqual(lead.estado, "SEGUIMIENTO")
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(lead.seguimientos.count(), 1)

    def test_convertir_desde_la_pantalla(self):
        lead = self.lead(interes="PAQUETE", detalle="Galápagos", notas="Viaja con su esposa")
        url = reverse("crm:lead_convertir", args=[lead.pk])
        inicial = self.client.get(url).context["form"].initial
        self.assertEqual((inicial["linea"], inicial["nombres"], inicial["observaciones"]),
                         ("PAQUETES", "Luis Mora", "Galápagos\nViaja con su esposa"))
        # La identificación es obligatoria para el cliente.
        datos = {"linea": "PAQUETES", "nombres": "Luis Mora", "tipo_identificacion": "CEDULA", "telefono": "0991234567"}
        self.assertEqual(self.client.post(url, datos).status_code, 200)
        self.assertFalse(Cliente.objects.exists())
        respuesta = self.client.post(url, datos | {"identificacion": "1710034065"})
        cliente = Cliente.objects.get()
        self.assertRedirects(respuesta, reverse("crm:cliente_detalle", args=[cliente.pk]))
        lead.refresh_from_db()
        self.assertEqual((lead.estado, lead.cliente), ("CONVERTIDO", cliente))
        self.assertEqual(self.client.get(reverse("crm:cliente_detalle", args=[cliente.pk])).context["lead"], lead)
        # Ya convertido: no se vuelve a convertir.
        self.assertRedirects(self.client.post(url, datos | {"identificacion": "0102030405"}),
                             reverse("crm:lead_detalle", args=[lead.pk]))
        self.assertEqual(Cliente.objects.count(), 1)

    # ------------------------------------------------------------------ clientes y proveedores
    def test_clientes_crear_editar_y_filtrar(self):
        url = reverse("crm:cliente_crear")
        datos = {"linea": "VISAS", "nombres": "María Pérez", "tipo_identificacion": "CEDULA", "identificacion": "1710034065"}
        self.client.post(url, datos)
        cliente = Cliente.objects.get()
        self.assertEqual((cliente.codigo, cliente.registrado_por, cliente.empresa), ("CLI-0001", self.contadora, self.multivisas))
        # La misma identificación dos veces en la misma empresa, o una cédula inválida: no se guarda.
        self.assertEqual(self.client.post(url, datos).status_code, 200)
        self.assertEqual(self.client.post(url, datos | {"identificacion": "1710034066"}).status_code, 200)
        self.assertEqual(Cliente.objects.count(), 1)
        paquete = self.cliente(identificacion="0102030405", linea="PAQUETES")
        editar = reverse("crm:cliente_editar", args=[cliente.pk])
        self.client.post(editar, {k: v for k, v in self.datos_formulario(editar).items() if k != "activo"})
        cliente.refresh_from_db()
        self.assertFalse(cliente.activo)
        lista = reverse("crm:clientes")
        codigos = lambda **p: [c.pk for c in self.client.get(lista, p).context["clientes"]]  # noqa: E731
        self.assertEqual(codigos(), [paquete.pk])
        self.assertEqual(codigos(estado="inactivos"), [cliente.pk])
        self.assertEqual(set(codigos(estado="todos")), {cliente.pk, paquete.pk})
        self.assertEqual(codigos(estado="todos", linea="VISAS"), [cliente.pk])
        self.assertEqual(codigos(estado="todos", q="0102030405"), [paquete.pk])

    def test_detalle_de_cliente_suma_entradas_y_salidas(self):
        cliente = self.cliente()
        caja = self.caja()
        self.mov(caja, Tipo.INGRESO, "120", cliente=cliente)
        self.mov(caja, Tipo.INGRESO, "30", cliente=cliente)
        anulado = self.mov(caja, Tipo.INGRESO, "999", cliente=cliente)
        servicios.anular_movimiento(self.contadora, anulado, "Duplicado")
        totales = self.client.get(reverse("crm:cliente_detalle", args=[cliente.pk])).context["totales"]
        self.assertEqual((totales["entradas"], totales["salidas"]), (D("150.00"), 0))

    def test_proveedores_crear_editar_y_filtrar(self):
        url = reverse("crm:proveedor_crear")
        datos = {"nombre": "Avianca", "tipo": "AEROLINEA", "tipo_identificacion": "RUC", "identificacion": "1790016919001",
                 "condicion_pago": "CREDITO"}
        # A crédito exige los días.
        self.assertContains(self.client.post(url, datos), "Indique a cuántos días")
        self.client.post(url, datos | {"dias_credito": "30"})
        avianca = Proveedor.objects.get()
        self.assertEqual((avianca.codigo, avianca.dias_credito), ("PRV-0001", 30))
        self.assertContains(self.client.post(url, datos | {"nombre": "Otra", "dias_credito": "30"}), "Ya hay un proveedor")
        editar = reverse("crm:proveedor_editar", args=[avianca.pk])
        self.client.post(editar, self.datos_formulario(editar) | {"condicion_pago": "CONTADO"})
        avianca.refresh_from_db()
        self.assertEqual((avianca.condicion_pago, avianca.dias_credito), ("CONTADO", None))
        hotel = servicios.guardar_con_codigo(Proveedor(empresa=self.multivisas, nombre="Hotel Quito", tipo="HOTEL"), "PRV")
        lista = reverse("crm:proveedores")
        nombres = lambda **p: [x.nombre for x in self.client.get(lista, p).context["proveedores"]]  # noqa: E731
        self.assertEqual(nombres(tipo="HOTEL"), ["Hotel Quito"])
        self.assertEqual(nombres(q="avian"), ["Avianca"])
        self.assertEqual(self.client.get(reverse("crm:proveedor_detalle", args=[hotel.pk])).status_code, 200)

    # ------------------------------------------------------------------ empresas y permisos
    def test_cada_empresa_ve_solo_su_crm(self):
        lead_tyt = self.lead(empresa=self.tyt, nombres="De T&T")
        cliente_tyt = self.cliente(empresa=self.tyt)
        proveedor_tyt = servicios.guardar_con_codigo(Proveedor(empresa=self.tyt, nombre="Operador T&T"), "PRV")
        rutas = [reverse("crm:lead_detalle", args=[lead_tyt.pk]), reverse("crm:lead_editar", args=[lead_tyt.pk]),
                 reverse("crm:lead_convertir", args=[lead_tyt.pk]), reverse("crm:cliente_detalle", args=[cliente_tyt.pk]),
                 reverse("crm:cliente_editar", args=[cliente_tyt.pk]), reverse("crm:proveedor_detalle", args=[proveedor_tyt.pk]),
                 reverse("crm:proveedor_editar", args=[proveedor_tyt.pk])]
        for ruta in rutas:
            self.assertEqual(self.client.get(ruta).status_code, 404, ruta)
        self.assertEqual(self.client.post(reverse("crm:lead_seguimiento", args=[lead_tyt.pk]),
                                          {"nota": "x", "estado": "CONTACTADO"}).status_code, 404)
        # Al cambiar de empresa se ven.
        self.client.post(reverse("contabilidad:cambiar_empresa"), {"empresa": self.tyt.pk})
        for ruta in rutas:
            self.assertEqual(self.client.get(ruta).status_code, 200, ruta)
        self.client.post(reverse("crm:lead_crear"), {"nombres": "Nuevo en T&T", "telefono": "0991112233",
                                                     "interes": "VISA", "origen": "WEB"})
        self.assertEqual(Lead.objects.get(nombres="Nuevo en T&T").empresa, self.tyt)

    def test_el_vendedor_no_entra_al_crm(self):
        lead = self.lead()
        self.client.force_login(self.vendedor)
        for ruta in (reverse("crm:leads"), reverse("crm:lead_crear"), reverse("crm:lead_detalle", args=[lead.pk]),
                     reverse("crm:clientes"), reverse("crm:proveedores")):
            self.assertEqual(self.client.get(ruta).status_code, 403, ruta)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("crm:leads")).status_code, 302)

# --------------------------------------------------------------------------- pantallas
class PantallasTests(BaseContabilidad):
    def setUp(self):
        self.client.force_login(self.contadora)

    def test_todas_las_listas_abren(self):
        caja = self.caja()
        self.mov(caja, Tipo.INGRESO, "5")
        asiento = self.asiento()
        cliente = self.cliente()
        lead = Lead.objects.create(empresa=self.multivisas, nombres="Luis", correo="l@x.ec")
        proveedor = servicios.guardar_con_codigo(Proveedor(empresa=self.multivisas, nombre="Avianca"), "PRV")
        rutas = [reverse(n) for n in (
            "contabilidad:inicio", "contabilidad:cajas", "contabilidad:movimientos", "contabilidad:movimiento_crear",
            "contabilidad:traspaso_crear", "contabilidad:plan_cuentas", "contabilidad:cuenta_crear", "contabilidad:diario",
            "contabilidad:asiento_crear", "contabilidad:saldos_iniciales", "contabilidad:balance", "contabilidad:activos",
            "contabilidad:activo_crear", "contabilidad:caja_crear", "crm:leads", "crm:lead_crear", "crm:clientes",
            "crm:cliente_crear", "crm:proveedores", "crm:proveedor_crear")]
        rutas += [reverse("contabilidad:caja_detalle", args=[caja.pk]), reverse("contabilidad:asiento_detalle", args=[asiento.pk]),
                  reverse("contabilidad:asiento_editar", args=[asiento.pk]), reverse("crm:cliente_detalle", args=[cliente.pk]),
                  reverse("crm:lead_detalle", args=[lead.pk]), reverse("crm:lead_convertir", args=[lead.pk]),
                  reverse("crm:proveedor_detalle", args=[proveedor.pk]), reverse("contabilidad:mayor", args=[self.c["1.1.01"].pk]),
                  reverse("contabilidad:asiento_crear") + "?tipo=APERTURA"]
        for ruta in rutas:
            self.assertEqual(self.client.get(ruta).status_code, 200, ruta)

    def test_cada_empresa_ve_lo_suyo(self):
        caja_tyt = self.caja(empresa=self.tyt, nombre="Caja T&T")
        self.assertEqual(self.client.get(reverse("contabilidad:caja_detalle", args=[caja_tyt.pk])).status_code, 404)
        self.client.post(reverse("contabilidad:cambiar_empresa"), {"empresa": self.tyt.pk})
        self.assertEqual(self.client.session[CLAVE_SESION], self.tyt.pk)
        self.assertEqual(self.client.get(reverse("contabilidad:caja_detalle", args=[caja_tyt.pk])).status_code, 200)
        self.assertContains(self.client.get(reverse("contabilidad:cajas")), "Caja T&amp;T")

    def test_solo_el_balance_inicial_admite_fecha_futura(self):
        manana = HOY + timedelta(days=20)
        datos = {"fecha": manana.isoformat(), "tipo": "DIARIO", "concepto": "x",
                 "lineas-TOTAL_FORMS": "2", "lineas-INITIAL_FORMS": "0", "lineas-MIN_NUM_FORMS": "2",
                 "lineas-MAX_NUM_FORMS": "200",
                 "lineas-0-cuenta": self.c["1.1.01.01"].pk, "lineas-0-debe": "10",
                 "lineas-1-cuenta": self.c["3.1"].pk, "lineas-1-haber": "10"}
        r = self.client.post(reverse("contabilidad:asiento_crear"), datos)
        self.assertContains(r, "La fecha no puede ser futura")
        self.assertFalse(Asiento.objects.exists())
        datos["tipo"] = "APERTURA"
        self.client.post(reverse("contabilidad:asiento_crear") + "?tipo=APERTURA", datos)
        apertura = servicios.apertura_de(self.multivisas)
        self.assertEqual((apertura.fecha, apertura.estado), (manana, "BORRADOR"))

    def test_registrar_y_contabilizar_asiento_desde_la_pantalla(self):
        cliente = self.cliente()
        datos = {"fecha": HOY.isoformat(), "tipo": "DIARIO", "concepto": "Cobro trámite visa", "documento": "FAC-001",
                 "lineas-TOTAL_FORMS": "3", "lineas-INITIAL_FORMS": "0", "lineas-MIN_NUM_FORMS": "2", "lineas-MAX_NUM_FORMS": "200",
                 "lineas-0-cuenta": self.c["1.1.01.01"].pk, "lineas-0-debe": "120", "lineas-0-tercero": f"c:{cliente.pk}",
                 "lineas-1-cuenta": self.c["4.1.01.02"].pk, "lineas-1-haber": "120",
                 "accion": "contabilizar"}  # la tercera línea va vacía: se ignora
        r = self.client.post(reverse("contabilidad:asiento_crear"), datos)
        asiento = Asiento.objects.get()
        self.assertRedirects(r, reverse("contabilidad:asiento_detalle", args=[asiento.pk]))
        self.assertEqual((asiento.estado, asiento.numero, asiento.lineas.count()), ("CONTABILIZADO", 1, 2))
        self.assertEqual(asiento.lineas.get(debe=D("120")).cliente, cliente)

    def test_pantalla_y_excel_del_mayor(self):
        asiento = servicios.contabilizar(self.asiento(lineas=(("1.1.01.02", "60", "0"), ("4.1.01.02", "0", "60"))),
                                         self.contadora)
        r = self.client.get(reverse("contabilidad:mayor_inicio"))
        self.assertContains(r, "1.1.01.02")
        self.assertContains(r, "Cobro de trámite")
        self.assertContains(self.client.get(reverse("contabilidad:asiento_detalle", args=[asiento.pk])),
                            "Registrado en el libro mayor")
        r = self.client.get(reverse("contabilidad:mayor_inicio") + "?desde=&hasta=&formato=excel")
        self.assertEqual(r["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        import io

        from openpyxl import load_workbook
        hoja = load_workbook(io.BytesIO(r.content))["Libro mayor"]
        valores = [c.value for fila in hoja.iter_rows() for c in fila if c.value is not None]
        for esperado in ("LIBRO MAYOR", "Código de cuenta:", "1.1.01.02", "N.º asiento", "Saldo", "Total"):
            self.assertIn(esperado, valores)

    def test_libro_diario_como_el_excel(self):
        a = self.asiento(lineas=(("1.1.01.02", "60", "0"), ("4.1.01.02", "0", "60")), documento="FAC-001",
                         observaciones="Fondo de caja chica")
        servicios.contabilizar(a, self.contadora)
        self.asiento(lineas=(("1.1.01.01", "999", "0"), ("4.1.01.02", "0", "999")))  # borrador: fuera del libro
        libro = servicios.libro_diario(self.multivisas)
        self.assertEqual((len(libro.asientos), libro.debe, libro.haber, libro.cuadrado), (1, D("60"), D("60"), True))

        r = self.client.get(reverse("contabilidad:diario"))
        self.assertTemplateUsed(r, "contabilidad/libro_diario.html")
        for texto in ("LIBRO DIARIO", "N.º de comprobante", "FAC-001", "Fondo de caja chica", "TOTALES DEL PERÍODO",
                      "CUADRADO", "libro-multivisas"):
            self.assertContains(r, texto)
        self.assertNotContains(r, "999,00")
        # La lista de asientos (con borradores) sigue en su pestaña.
        self.assertTemplateUsed(self.client.get(reverse("contabilidad:diario") + "?vista=asientos"), "contabilidad/diario.html")
        self.assertTemplateUsed(self.client.get(reverse("contabilidad:diario") + "?estado=BORRADOR"), "contabilidad/diario.html")

        r = self.client.get(reverse("contabilidad:diario") + "?desde=&hasta=&formato=excel")
        import io

        from openpyxl import load_workbook
        hoja = load_workbook(io.BytesIO(r.content))["Libro diario"]
        self.assertEqual([c.value for c in hoja[5]], ["Fecha", "N.º asiento", "Nombre de la cuenta",
                                                      "Detalle / concepto de la operación", "N.º de comprobante",
                                                      "Debe ($)", "Haber ($)", "Observaciones"])
        self.assertEqual((hoja["B6"].value, hoja["E6"].value, hoja["F6"].value, hoja["G7"].value), (1, "FAC-001", 60, 60))
        self.assertEqual(hoja["A8"].value, "TOTALES DEL PERÍODO")
        self.assertIn("CUADRADO", hoja["H8"].value)
        self.assertEqual(hoja["A1"].fill.fgColor.rgb[-6:], "002352")  # marino de Multivisas

    def test_al_contabilizar_avisa_las_cuentas_del_mayor(self):
        asiento = self.asiento()
        r = self.client.post(reverse("contabilidad:asiento_contabilizar", args=[asiento.pk]), follow=True)
        self.assertContains(r, "registrado en el libro mayor (2 cuentas")

    def test_asiento_descuadrado_queda_en_borrador(self):
        datos = {"fecha": HOY.isoformat(), "tipo": "DIARIO", "concepto": "x", "lineas-TOTAL_FORMS": "2",
                 "lineas-INITIAL_FORMS": "0", "lineas-MIN_NUM_FORMS": "2", "lineas-MAX_NUM_FORMS": "200",
                 "lineas-0-cuenta": self.c["1.1.01.01"].pk, "lineas-0-debe": "120",
                 "lineas-1-cuenta": self.c["4.1.01.02"].pk, "lineas-1-haber": "100", "accion": "contabilizar"}
        self.client.post(reverse("contabilidad:asiento_crear"), datos)
        self.assertEqual(Asiento.objects.get().estado, "BORRADOR")

    def test_movimiento_con_soporte_desde_la_pantalla(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        caja = self.caja()
        with tempfile.TemporaryDirectory() as carpeta, self.settings(MEDIA_ROOT=carpeta):
            r = self.client.post(reverse("contabilidad:movimiento_crear"), {
                "cuenta": caja.pk, "tipo": Tipo.INGRESO, "fecha": HOY.isoformat(), "valor": "40", "concepto": "Abono visa",
                "contrapartida": self.c["4.1.01.02"].pk,
                "soporte": SimpleUploadedFile("recibo.pdf", b"%PDF-1.4 prueba", content_type="application/pdf")})
            self.assertRedirects(r, reverse("contabilidad:caja_detalle", args=[caja.pk]))
            m = caja.movimientos.get()
            self.assertEqual(m.soporte_mime, "application/pdf")
            self.assertEqual(self.client.get(reverse("contabilidad:movimiento_soporte", args=[m.pk])).status_code, 200)

    def test_convertir_lead_desde_la_pantalla(self):
        lead = Lead.objects.create(empresa=self.multivisas, nombres="Rosa Vera", telefono="0991112223")
        r = self.client.post(reverse("crm:lead_convertir", args=[lead.pk]), {
            "linea": "VISAS", "nombres": "Rosa Vera", "tipo_identificacion": "CEDULA", "identificacion": "1710034065",
            "telefono": "0991112223"})
        cliente = Cliente.objects.get()
        self.assertRedirects(r, reverse("crm:cliente_detalle", args=[cliente.pk]))
        lead.refresh_from_db()
        self.assertEqual(lead.cliente, cliente)


# --------------------------------------------------------------------------- activos
class ActivosTests(BaseContabilidad):
    def test_depreciacion_linea_recta(self):
        activo = ActivoFijo(empresa=self.multivisas, codigo="AF-1", descripcion="Laptop", cantidad=2,
                            valor_unitario=D("300"), fecha_compra=date(2025, 1, 15), vida_util_anios=3)
        self.assertEqual(activo.costo, D("600"))
        self.assertEqual(activo.depreciacion_acumulada(date(2026, 1, 15)), D("200"))  # 12 de 36 meses
        self.assertEqual(activo.valor_libros(date(2030, 1, 1)), D("0"))  # no pasa de la vida útil
        self.assertIsNone(ActivoFijo(valor_unitario=D("1")).depreciacion_acumulada())  # sin fecha ni vida útil

    def test_importar_inventario_del_excel(self):
        import openpyxl

        libro = openpyxl.Workbook()
        hoja = libro.active
        hoja.title = "INVENTARIO"
        for fila in [("INVENTARIO DE LA EMPRESA",), ("N", "Descripción", "Cantidad", "Valor unitario ($)", "Valor total ($)"),
                     (1, "Escritorios de oficina", 7, 100, "=D5*C5"), (10, "Cámara de seguridad", None, None, None),
                     (None, "TV 55", 1, 500, None), ("TOTAL", None, None, None, "=SUM(E5:E18)")]:
            hoja.append(fila)
        with tempfile.TemporaryDirectory() as carpeta:
            ruta = Path(carpeta) / "inventario.xlsx"
            libro.save(ruta)
            call_command("importar_activos_excel", str(ruta), empresa="multivisas", verbosity=0, stdout=open("/dev/null", "w"))
            call_command("importar_activos_excel", str(ruta), empresa="MULTIVISAS", stdout=open("/dev/null", "w"))
        activos = {a.descripcion: a for a in ActivoFijo.objects.filter(empresa=self.multivisas)}
        self.assertEqual(set(activos), {"Escritorios de oficina", "Cámara de seguridad", "TV 55"})
        self.assertEqual((activos["Escritorios de oficina"].costo, activos["Cámara de seguridad"].cantidad), (D("700"), 1))


# --------------------------------------------------------------------------- estados financieros y mayor
class EstadosFinancierosTests(BaseContabilidad):
    def contabilizar(self, *lineas, empresa=None, fecha=HOY, tipo=Asiento.Tipo.DIARIO):
        return servicios.contabilizar(self.asiento(empresa=empresa, fecha=fecha, tipo=tipo, lineas=lineas), self.contadora)

    def movimientos_del_mes(self):
        # Apertura: caja 500, bancos 1500 y equipos 1000, contra capital 3000.
        self.contabilizar(("1.1.01.01", "500", "0"), ("1.1.02.01", "1500", "0"), ("1.2.01.01", "1000", "0"),
                          ("3.1", "0", "3000"), fecha=HOY - timedelta(days=40), tipo=Asiento.Tipo.APERTURA)
        self.contabilizar(("1.1.02.01", "800", "0"), ("4.1.01.02", "0", "800"))      # cobro de trámites
        self.contabilizar(("5.1.01.01", "200", "0"), ("1.1.02.01", "0", "200"))         # honorarios externos (costo)
        self.contabilizar(("6.1.06", "150", "0"), ("1.1.01.01", "0", "150"))         # arriendo (gasto)
        self.contabilizar(("6.1.11", "50", "0"), ("1.2.02.01", "0", "50"))           # depreciación del mes
        self.contabilizar(("1.1.01.01", "99", "0"), ("4.2.02", "0", "99"), empresa=self.tyt)  # otra empresa
        self.asiento(lineas=(("1.1.01.01", "1000", "0"), ("4.1.01.02", "0", "1000")))  # borrador: no cuenta

    def test_estado_de_resultados(self):
        self.movimientos_del_mes()
        e = servicios.estado_resultados(self.multivisas)
        self.assertEqual((e["ingresos"].total, e["costos"].total, e["gastos"].total), (D("800"), D("200"), D("200")))
        self.assertEqual((e["utilidad_bruta"], e["resultado"]), (D("600"), D("400")))
        self.assertIn("4.1", [f.cuenta.codigo for f in e["ingresos"].filas])  # con sus grupos
        # Solo el período: la apertura de hace 40 días no tiene resultados, el mes sí.
        self.assertEqual(servicios.estado_resultados(self.multivisas, hasta=HOY - timedelta(days=1))["resultado"], D("0"))
        self.assertEqual(servicios.estado_resultados(self.tyt)["resultado"], D("99"))

    def test_estado_de_situacion_cuadra_con_el_resultado_sin_cerrar(self):
        self.movimientos_del_mes()
        e = servicios.estado_situacion(self.multivisas, HOY)
        # Activo: caja 350 + bancos 2100 + equipos 1000 − depreciación 50.
        self.assertEqual(e["activo"].total, D("3400"))
        self.assertEqual(e["pasivo"].total, D("0"))
        self.assertEqual((e["patrimonio"].total, e["resultado"], e["total_patrimonio"]), (D("3000"), D("400"), D("3400")))
        self.assertTrue(e["cuadra"])
        depreciacion = next(f for f in e["activo"].filas if f.cuenta.codigo == "1.2.02.01")
        self.assertEqual(depreciacion.valor, D("-50"))  # correctora: resta del activo
        # A la fecha de la apertura, solo la apertura.
        antes = servicios.estado_situacion(self.multivisas, HOY - timedelta(days=30))
        self.assertEqual((antes["activo"].total, antes["resultado"], antes["cuadra"]), (D("3000"), D("0"), True))

    def test_pantallas(self):
        self.movimientos_del_mes()
        self.client.force_login(self.contadora)
        respuesta = self.client.get(reverse("contabilidad:estado_resultados"))
        self.assertContains(respuesta, "Utilidad del período")
        self.assertContains(respuesta, "400,00")
        self.assertEqual(self.client.get(reverse("contabilidad:estado_resultados") + "?nivel=1").status_code, 200)
        respuesta = self.client.get(reverse("contabilidad:estado_situacion"))
        self.assertContains(respuesta, "Cuadra: activo = pasivo + patrimonio")
        self.assertContains(respuesta, "3.400,00")
        respuesta = self.client.get(reverse("contabilidad:mayor_inicio"))
        # La vista arma una tarjeta por cuenta (antes `con_movimiento`); solo las de la empresa elegida.
        con_movimiento = {t.cuenta.codigo for t in respuesta.context["tarjetas"]}
        self.assertIn("6.1.06", con_movimiento)
        self.assertNotIn("4.2.02", con_movimiento)  # movimiento de T&T
        cuenta = self.c["1.1.02.01"]
        self.assertRedirects(self.client.get(reverse("contabilidad:mayor_inicio"), {"cuenta": cuenta.pk, "desde": "2026-01-01"}),
                             reverse("contabilidad:mayor", args=[cuenta.pk]) + "?desde=2026-01-01", fetch_redirect_response=False)

    def test_el_vendedor_no_ve_los_estados(self):
        self.client.force_login(self.vendedor)
        for nombre in ("contabilidad:estado_resultados", "contabilidad:estado_situacion", "contabilidad:mayor_inicio"):
            self.assertEqual(self.client.get(reverse(nombre)).status_code, 403, nombre)


# --------------------------------------------------------------------------- balance inicial desde Excel
class BalanceInicialTests(BaseContabilidad):
    CORTE = HOY - timedelta(days=10)

    def setUp(self):
        self.client.force_login(self.contadora)

    def excel(self, filas, hoja="SALDOS_INICIALES", nombre="saldos.xlsx"):
        import io

        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile
        libro = openpyxl.Workbook()
        h = libro.active
        h.title = hoja
        h.append(["SALDOS INICIALES"])
        h.append(["Fecha corte", "Código cuenta", "Cuenta", "Debe", "Haber", "Observaciones"])
        for fila in filas:
            h.append(fila)
        salida = io.BytesIO()
        libro.save(salida)
        return SimpleUploadedFile(nombre, salida.getvalue())

    def subir(self, filas, **extra):
        return self.client.post(reverse("contabilidad:balance_inicial_importar"), {"archivo": self.excel(filas, **extra)})

    def test_lee_la_hoja_saldos_iniciales_y_no_guarda_nada(self):
        r = self.subir([
            (self.CORTE, "1.1.01.01", "CAJA GENERAL ", 0, None, None),
            (self.CORTE, "1.1.01.02", "CAJA CHICA", 67.05, None, "Arqueo"),
            (self.CORTE, "1.1.02.01", "Banco", "1.200,50", None, None),
            (self.CORTE, "3.1", "Capital social", None, 1267.55, None),
            (None, None, "TOTAL", 1267.55, 1267.55, None),
        ])
        self.assertTemplateUsed(r, "contabilidad/asiento_form.html")
        self.assertContains(r, "Se leyeron 3 líneas")
        self.assertContains(r, "Se omitieron 1 filas en cero")
        self.assertFalse(Asiento.objects.exists())
        lineas = r.context["lineas"]
        self.assertEqual([f.initial["cuenta"] for f in lineas],
                         [self.c[c].pk for c in ("1.1.01.02", "1.1.02.01", "3.1")])
        self.assertEqual(lineas.forms[1].initial["debe"], D("1200.50"))
        self.assertEqual(r.context["form"].initial["fecha"], self.CORTE)
        self.assertContains(r, 'action="/contabilidad/diario/nuevo/?tipo=APERTURA"')

    def test_avisa_cuentas_que_no_encuentra_y_el_descuadre(self):
        r = self.subir([(self.CORTE, "1.02", "BANCO ", 50, None, None),
                        (self.CORTE, "1.1.01", "Caja", 10, None, None),
                        (self.CORTE, "9.9.9", "Caja chica", 5, None, None)])
        avisos = " ".join(r.context["importado"].avisos)
        self.assertIn("«1.02 BANCO»: no está en el plan", avisos)
        self.assertIn("1.1.01 es una cuenta de grupo", avisos)
        self.assertIn("se tomó «1.1.01.02", avisos)  # por el nombre
        self.assertIn("se agregó una línea de $65.00 al haber", avisos)
        ultima = r.context["lineas"].forms[-1].initial
        self.assertEqual((ultima["cuenta"], ultima["haber"]), (None, D("65.00")))

    def test_guardar_lo_revisado_crea_la_apertura(self):
        datos = {"fecha": self.CORTE.isoformat(), "tipo": "APERTURA", "concepto": "Balance inicial",
                 "lineas-TOTAL_FORMS": "3", "lineas-INITIAL_FORMS": "3", "lineas-MIN_NUM_FORMS": "2",
                 "lineas-MAX_NUM_FORMS": "200",
                 "lineas-0-cuenta": self.c["1.1.01.02"].pk, "lineas-0-debe": "67.05",
                 "lineas-1-cuenta": "", "lineas-1-haber": "67.05",
                 "lineas-2-cuenta": "", "lineas-2-debe": "", "lineas-2-haber": "",  # línea vaciada: se ignora
                 "accion": "contabilizar"}
        url = reverse("contabilidad:asiento_crear") + "?tipo=APERTURA"
        r = self.client.post(url, datos)
        self.assertContains(r, "Elija la cuenta de esta línea.")
        self.assertFalse(Asiento.objects.exists())
        datos["lineas-1-cuenta"] = self.c["3.1"].pk
        self.client.post(url, datos)
        apertura = servicios.apertura_de(self.multivisas)
        self.assertEqual((apertura.estado, apertura.fecha, servicios.totales(apertura)),
                         ("CONTABILIZADO", self.CORTE, (D("67.05"), D("67.05"))))

    def test_reemplaza_un_borrador_pero_no_una_apertura_contabilizada(self):
        borrador = self.asiento(tipo="APERTURA", lineas=(("1.1.01.01", "10", "0"), ("3.1", "0", "10")))
        r = self.subir([(self.CORTE, "1.1.01.02", "Caja chica", 20, None, None),
                        (self.CORTE, "3.1", "Capital", None, 20, None)])
        self.assertContains(r, f'action="/contabilidad/diario/{borrador.pk}/editar/"')
        self.assertEqual(servicios.totales(borrador), (D("10"), D("10")))  # sin cambios hasta guardar
        servicios.contabilizar(borrador, self.contadora)
        r = self.subir([(self.CORTE, "1.1.01.02", "Caja chica", 20, None, None)])
        self.assertRedirects(r, reverse("contabilidad:asiento_detalle", args=[borrador.pk]))

    def test_archivos_que_no_sirven(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        r = self.client.post(reverse("contabilidad:balance_inicial_importar"),
                             {"archivo": SimpleUploadedFile("saldos.csv", b"a;b")}, follow=True)
        self.assertContains(r, "formato Excel")
        r = self.client.post(reverse("contabilidad:balance_inicial_importar"),
                             {"archivo": SimpleUploadedFile("saldos.xlsx", b"no es excel")}, follow=True)
        self.assertContains(r, "No se pudo abrir el Excel")
        r = self.client.post(reverse("contabilidad:balance_inicial_importar"),
                             {"archivo": self.excel([(self.CORTE, "1.1.01.01", "Caja", 0, 0, None)])}, follow=True)
        self.assertContains(r, "no tiene saldos")
        self.client.force_login(self.vendedor)
        self.assertEqual(self.subir([]).status_code, 403)

    def test_plantilla_con_el_plan_de_cuentas_se_puede_volver_a_subir(self):
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import load_workbook
        r = self.client.get(reverse("contabilidad:balance_inicial_plantilla") + f"?fecha={self.CORTE:%Y-%m-%d}")
        libro = load_workbook(io.BytesIO(r.content))
        hoja = libro["SALDOS_INICIALES"]
        codigos = [hoja.cell(f, 2).value for f in range(6, hoja.max_row)]
        self.assertIn("1.1.01.02", codigos)
        self.assertNotIn("1.1.01", codigos)  # solo cuentas de movimiento
        fila = 6 + codigos.index("1.1.01.02")
        hoja.cell(fila, 4, 30)
        hoja.cell(6 + codigos.index("3.1"), 5, 30)
        salida = io.BytesIO()
        libro.save(salida)
        r = self.client.post(reverse("contabilidad:balance_inicial_importar"),
                             {"archivo": SimpleUploadedFile("plantilla.xlsx", salida.getvalue())})
        self.assertContains(r, "Se leyeron 2 líneas")
        self.assertEqual(r.context["form"].initial["fecha"], self.CORTE)

    def test_pantalla_de_balance_inicial(self):
        r = self.client.get(reverse("contabilidad:saldos_iniciales"))
        for texto in ("todavía no tiene balance inicial", "Subir desde Excel", "Descargar plantilla", "Registrarlo a mano"):
            self.assertContains(r, texto)


# --------------------------------------------------------------------------- caja y bancos → libro diario
class ConexionDiarioTests(BaseContabilidad):
    def banco(self, empresa=None):
        return self.caja(empresa=empresa, saldo=D("0"), nombre="Pichincha", tipo=CuentaFinanciera.Tipo.CORRIENTE)

    def test_ingreso_y_egreso_contabilizan_su_asiento(self):
        caja = self.caja()
        cliente = self.cliente()
        ingreso = self.mov(caja, Tipo.INGRESO, "50", cliente=cliente, referencia="REC-1", concepto="Abono visa")
        a = ingreso.asiento
        self.assertEqual((a.estado, a.numero, a.empresa, a.fecha, a.documento, a.concepto),
                         ("CONTABILIZADO", 1, self.multivisas, HOY, "REC-1", "Abono visa"))
        self.assertEqual([(l.cuenta.codigo, l.debe, l.haber, l.cliente) for l in a.lineas.all()],
                         [("1.1.01.01", D("50"), D("0"), None), ("4.1.01.02", D("0"), D("50"), cliente)])
        egreso = self.mov(caja, Tipo.EGRESO, "20", contrapartida="6.1.07")
        self.assertEqual([(l.cuenta.codigo, l.debe, l.haber) for l in egreso.asiento.lineas.all()],
                         [("6.1.07", D("20"), D("0")), ("1.1.01.01", D("0"), D("20"))])
        # Todo lo demás se llena solo: mayor, balance y estado de resultados.
        _, _, final = servicios.libro_mayor(self.multivisas, self.c["1.1.01.01"])
        self.assertEqual(final, D("30"))
        resultados = servicios.estado_resultados(self.multivisas)
        self.assertEqual(resultados["resultado"], D("30"))

    def test_multivisas_y_tyt_no_se_mezclan(self):
        m = self.mov(self.caja(), Tipo.INGRESO, "70")
        t = self.mov(self.caja(empresa=self.tyt), Tipo.INGRESO, "5")
        self.assertEqual((m.asiento.empresa, m.asiento.numero), (self.multivisas, 1))
        self.assertEqual((t.asiento.empresa, t.asiento.numero), (self.tyt, 1))  # numeración propia
        _, debe_mv, _ = servicios.balance_comprobacion(self.multivisas)
        _, debe_tyt, _ = servicios.balance_comprobacion(self.tyt)
        self.assertEqual((debe_mv, debe_tyt), (D("70"), D("5")))
        with self.assertRaisesMessage(ValidationError, "otra empresa"):
            self.mov(self.caja(nombre="Caja 2"), Tipo.INGRESO, "1", cliente=self.cliente(empresa=self.tyt))
        self.assertEqual(Asiento.objects.filter(empresa=self.multivisas).count(), 1)  # no quedó nada a medias

    def test_traspaso_es_un_solo_asiento(self):
        caja, banco = self.caja(), self.banco()
        salida = servicios.registrar_traspaso(self.contadora, origen=caja, destino=banco, fecha=HOY, valor=D("80"),
                                              concepto="Depósito de la caja", referencia="P-1")
        self.assertEqual(salida.asiento_id, salida.traspaso.asiento_id)
        self.assertEqual([(l.cuenta.codigo, l.debe, l.haber) for l in salida.asiento.lineas.all()],
                         [("1.1.02.01", D("80"), D("0")), ("1.1.01.01", D("0"), D("80"))])
        servicios.anular_movimiento(self.contadora, salida, "Papeleta equivocada")
        self.assertEqual(Asiento.objects.get(pk=salida.asiento_id).estado, "ANULADO")

    def test_anular_el_movimiento_anula_su_asiento_y_no_al_reves(self):
        m = self.mov(self.caja(), Tipo.INGRESO, "50")
        with self.assertRaisesMessage(ValidationError, "anule el movimiento"):
            servicios.anular_asiento(m.asiento, self.contadora, "x")
        servicios.anular_movimiento(self.contadora, m, "Duplicado")
        m.asiento.refresh_from_db()
        self.assertEqual((m.asiento.estado, m.asiento.motivo_anulacion),
                         ("ANULADO", "Movimiento de caja/bancos anulado: Duplicado"))
        self.assertEqual(servicios.balance_comprobacion(self.multivisas)[1], D("0"))

    def test_si_el_movimiento_falla_no_queda_asiento(self):
        caja = self.caja(saldo=D("10"), fecha=HOY - timedelta(days=5))
        with self.assertRaises(ValidationError):
            self.mov(caja, Tipo.INGRESO, "5", fecha=HOY - timedelta(days=6))  # antes del saldo inicial: lo frena la base
        with self.assertRaisesMessage(ValidationError, "misma cuenta"):
            self.mov(caja, Tipo.INGRESO, "5", contrapartida="1.1.01.01")
        with self.assertRaisesMessage(ValidationError, "no admite movimientos"):
            self.mov(caja, Tipo.INGRESO, "5", contrapartida="4.1.01")
        self.assertFalse(Asiento.objects.exists())

    def test_desde_la_pantalla(self):
        self.client.force_login(self.contadora)
        caja = self.caja()
        datos = {"cuenta": caja.pk, "tipo": Tipo.EGRESO, "fecha": HOY.isoformat(), "valor": "12", "concepto": "Luz"}
        r = self.client.post(reverse("contabilidad:movimiento_crear"), datos)
        self.assertContains(r, "Contrapartida")
        self.assertFalse(caja.movimientos.exists())
        datos["contrapartida"] = self.c["6.1.07"].pk
        r = self.client.post(reverse("contabilidad:movimiento_crear"), datos, follow=True)
        m = caja.movimientos.get()
        self.assertContains(r, f"Asiento N.º {m.asiento.numero} contabilizado")
        self.assertContains(r, f"asiento N.º {m.asiento.numero}")
        r = self.client.get(reverse("contabilidad:asiento_detalle", args=[m.asiento_id]))
        self.assertContains(r, "Generado automáticamente desde Caja y bancos")
        self.assertContains(r, "anule el movimiento en Caja y bancos")


# --------------------------------------------------------------------------- facturación
class FacturacionTests(BaseContabilidad):
    def emitir(self, cliente=None, lineas=None, **extra):
        lineas = lineas or [
            {"tipo": "VISA", "descripcion": "Visa de turismo EE. UU.", "cantidad": 2, "precio_unitario": D("100"),
             "descuento": D("10"), "tarifa_iva": 15},
            {"tipo": "PAQUETE", "descripcion": "Paquete Cancún 5 días", "cantidad": 1, "precio_unitario": D("500"),
             "descuento": D("0"), "tarifa_iva": 0},
        ]
        return servicios.emitir_factura(self.contadora, empresa=extra.pop("empresa", self.multivisas),
                                        cliente=cliente or self.cliente(), fecha=extra.pop("fecha", HOY), lineas=lineas,
                                        forma_pago=extra.pop("forma_pago", "CREDITO"), **extra)

    def test_emitir_calcula_totales_y_contabiliza(self):
        f = self.emitir()
        self.assertEqual(f.numero, 1)
        self.assertEqual((f.subtotal_iva, f.subtotal_0, f.descuento, f.iva, f.total),
                         (D("190.00"), D("500.00"), D("10.00"), D("28.50"), D("718.50")))
        self.assertEqual(f.asiento.estado, Asiento.Estado.CONTABILIZADO)
        lineas = {l.cuenta.codigo: (l.debe, l.haber) for l in f.asiento.lineas.select_related("cuenta")}
        self.assertEqual(lineas, {"1.1.03.01": (D("718.50"), 0), "4.1.01.01": (0, D("190.00")),
                                  "4.1.01.02": (0, D("500.00")), "2.1.03.01": (0, D("28.50"))})
        self.assertEqual(f.pendiente(), D("718.50"))

    def test_iva_redondeo_hacia_arriba(self):
        t = servicios.calcular([{"cantidad": 1, "precio_unitario": D("0.10"), "descuento": 0, "tarifa_iva": 15}])
        self.assertEqual(t.iva, D("0.02"))  # 0.015 -> 0.02

    def test_numeracion_por_empresa(self):
        self.assertEqual([self.emitir().numero, self.emitir(cliente=Cliente.objects.get()).numero], [1, 2])
        cliente_tyt = self.cliente(empresa=self.tyt)
        self.assertEqual(self.emitir(cliente=cliente_tyt, empresa=self.tyt).numero, 1)

    def test_cliente_de_otra_empresa_no(self):
        with self.assertRaises(ValidationError):
            self.emitir(cliente=self.cliente(empresa=self.tyt))

    def test_cobros_parciales_hasta_pagar(self):
        f = self.emitir()
        banco = self.caja(tipo=CuentaFinanciera.Tipo.CORRIENTE, nombre="Pichincha", saldo=D("0"))
        cobro = servicios.registrar_cobro(self.contadora, f, cuenta=banco, fecha=HOY, valor=D("300"), tipo=Tipo.TRANSFERENCIA_RECIBIDA)
        self.assertEqual(cobro.asiento.lineas.get(haber__gt=0).cuenta.codigo, "1.1.03.01")
        self.assertEqual(f.pendiente(), D("418.50"))
        with self.assertRaises(ValidationError):
            servicios.registrar_cobro(self.contadora, f, cuenta=banco, fecha=HOY, valor=D("500"), tipo=Tipo.DEPOSITO)
        servicios.registrar_cobro(self.contadora, f, cuenta=banco, fecha=HOY, valor=D("418.50"), tipo=Tipo.DEPOSITO)
        self.assertEqual(f.pendiente(), 0)
        self.assertEqual(servicios.saldo(banco), D("718.50"))

    def test_la_base_impide_cobrar_de_mas(self):
        f = self.emitir()
        caja = self.caja(saldo=D("0"))
        with self.assertRaises(DatabaseError), transaction.atomic():
            MovimientoFinanciero.objects.create(cuenta=caja, fecha=HOY, tipo=Tipo.INGRESO, concepto="x", valor=D("800"),
                                                cliente=f.cliente, factura=f)

    def test_comprobante_no_se_modifica_ni_se_borra(self):
        f = self.emitir()
        with self.assertRaises(DatabaseError), transaction.atomic():
            type(f).objects.filter(pk=f.pk).update(total=D("1"))
        with self.assertRaises(DatabaseError), transaction.atomic():
            f.lineas.update(descripcion="Otra cosa")
        with self.assertRaises(DatabaseError), transaction.atomic():
            type(f).objects.filter(pk=f.pk).delete()

    def test_anular_exige_anular_antes_los_cobros(self):
        f = self.emitir()
        caja = self.caja(saldo=D("0"))
        cobro = servicios.registrar_cobro(self.contadora, f, cuenta=caja, fecha=HOY, valor=D("100"), tipo=Tipo.INGRESO)
        with self.assertRaises(ValidationError):
            servicios.anular_factura(self.contadora, f, "Error de cliente")
        servicios.anular_movimiento(self.contadora, cobro, "Devolución")
        servicios.anular_factura(self.contadora, f, "Error de cliente")
        f.refresh_from_db()
        self.assertTrue(f.anulada)
        self.assertEqual(f.asiento.estado, Asiento.Estado.ANULADO)
        self.assertEqual(f.pendiente(), 0)
        with self.assertRaises(ValidationError):
            servicios.registrar_cobro(self.contadora, f, cuenta=caja, fecha=HOY, valor=D("1"), tipo=Tipo.INGRESO)

    def test_el_asiento_del_comprobante_no_se_anula_solo(self):
        f = self.emitir()
        with self.assertRaises(ValidationError):
            servicios.anular_asiento(f.asiento, self.contadora, "Prueba")
        with self.assertRaisesMessage(ValidationError, "comprobante de venta vigente"):  # lo impide la base
            servicios._anular(f.asiento, self.contadora, "Prueba")

    def test_pantallas(self):
        self.client.force_login(self.contadora)
        cliente = self.cliente()
        respuesta = self.client.post(reverse("contabilidad:factura_crear"), {
            "cliente": cliente.pk, "fecha": HOY.isoformat(), "forma_pago": "EFECTIVO", "vendedor": "", "observaciones": "",
            "lineas-TOTAL_FORMS": "2", "lineas-INITIAL_FORMS": "0", "lineas-MIN_NUM_FORMS": "1", "lineas-MAX_NUM_FORMS": "50",
            "lineas-0-tipo": "VISA", "lineas-0-descripcion": "Visa Schengen", "lineas-0-cantidad": "1",
            "lineas-0-precio_unitario": "80", "lineas-0-descuento": "", "lineas-0-tarifa_iva": "15",
            "lineas-1-tipo": "VISA", "lineas-1-descripcion": "", "lineas-1-cantidad": "1",
            "lineas-1-precio_unitario": "", "lineas-1-descuento": "", "lineas-1-tarifa_iva": "15"})
        f = cliente.facturas.get()
        self.assertRedirects(respuesta, reverse("contabilidad:factura_detalle", args=[f.pk]))
        self.assertEqual(f.total, D("92.00"))
        caja = self.caja(saldo=D("0"))
        respuesta = self.client.post(reverse("contabilidad:factura_cobrar", args=[f.pk]), {
            "cuenta": caja.pk, "tipo": "INGRESO", "fecha": HOY.isoformat(), "valor": "92", "referencia": ""})
        self.assertRedirects(respuesta, reverse("contabilidad:factura_detalle", args=[f.pk]))
        self.assertEqual(f.pendiente(), 0)
        for ruta in (reverse("contabilidad:facturas"), reverse("contabilidad:facturas") + "?estado=pendientes&tipo=VISA&q=Schengen",
                     reverse("contabilidad:factura_crear"), reverse("contabilidad:factura_detalle", args=[f.pk]),
                     reverse("contabilidad:factura_imprimir", args=[f.pk]), reverse("crm:cliente_detalle", args=[cliente.pk]),
                     reverse("contabilidad:asiento_detalle", args=[f.asiento_id])):
            self.assertEqual(self.client.get(ruta).status_code, 200, ruta)
        lista = self.client.get(reverse("contabilidad:facturas")).content.decode()
        self.assertIn('href="/contabilidad/facturas/"', lista)  # entrada propia en el menú lateral
        impreso = self.client.get(reverse("contabilidad:factura_imprimir", args=[f.pk])).content.decode()
        self.assertIn("logo-multivisa-horizontal.png", impreso)
        self.assertIn("PAGADO", impreso)
        self.client.force_login(self.vendedor)
        self.assertEqual(self.client.get(reverse("contabilidad:facturas")).status_code, 403)
