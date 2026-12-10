from django.urls import path

from . import views, views_facturas

app_name = "contabilidad"

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("empresa/", views.cambiar_empresa, name="cambiar_empresa"),
    # Caja y bancos
    path("cajas/", views.cajas, name="cajas"),
    path("cajas/nueva/", views.caja_crear, name="caja_crear"),
    path("cajas/<int:pk>/", views.caja_detalle, name="caja_detalle"),
    path("cajas/<int:pk>/editar/", views.caja_editar, name="caja_editar"),
    path("movimientos/", views.movimientos, name="movimientos"),
    path("movimientos/nuevo/", views.movimiento_crear, name="movimiento_crear"),
    path("movimientos/traspaso/", views.traspaso_crear, name="traspaso_crear"),
    path("movimientos/<int:pk>/anular/", views.movimiento_anular, name="movimiento_anular"),
    path("movimientos/<int:pk>/conciliar/", views.movimiento_conciliar, name="movimiento_conciliar"),
    path("movimientos/<int:pk>/soporte/", views.movimiento_soporte, name="movimiento_soporte"),
    # Facturación (comprobantes de venta internos)
    path("facturas/", views_facturas.facturas, name="facturas"),
    path("facturas/nueva/", views_facturas.factura_crear, name="factura_crear"),
    path("facturas/<int:pk>/", views_facturas.factura_detalle, name="factura_detalle"),
    path("facturas/<int:pk>/imprimir/", views_facturas.factura_imprimir, name="factura_imprimir"),
    path("facturas/<int:pk>/cobrar/", views_facturas.factura_cobrar, name="factura_cobrar"),
    path("facturas/<int:pk>/anular/", views_facturas.factura_anular, name="factura_anular"),
    # Plan de cuentas
    path("plan/", views.plan_cuentas, name="plan_cuentas"),
    path("plan/nueva/", views.cuenta_crear, name="cuenta_crear"),
    path("plan/<int:pk>/editar/", views.cuenta_editar, name="cuenta_editar"),
    # Libro diario
    path("diario/", views.diario, name="diario"),
    path("diario/nuevo/", views.asiento_crear, name="asiento_crear"),
    path("diario/<int:pk>/", views.asiento_detalle, name="asiento_detalle"),
    path("diario/<int:pk>/editar/", views.asiento_editar, name="asiento_editar"),
    path("diario/<int:pk>/contabilizar/", views.asiento_contabilizar, name="asiento_contabilizar"),
    path("diario/<int:pk>/anular/", views.asiento_anular, name="asiento_anular"),
    path("diario/<int:pk>/borrar/", views.asiento_borrar, name="asiento_borrar"),
    path("saldos-iniciales/", views.saldos_iniciales, name="saldos_iniciales"),
    path("saldos-iniciales/importar/", views.balance_inicial_importar, name="balance_inicial_importar"),
    path("saldos-iniciales/plantilla/", views.balance_inicial_plantilla, name="balance_inicial_plantilla"),
    # Balance y mayor
    path("balance/", views.balance, name="balance"),
    path("mayor/", views.mayor_inicio, name="mayor_inicio"),
    path("mayor/<int:pk>/", views.mayor, name="mayor"),
    path("estado-resultados/", views.estado_resultados, name="estado_resultados"),
    path("situacion-financiera/", views.estado_situacion, name="estado_situacion"),
    # Activos fijos
    path("activos/", views.activos, name="activos"),
    path("activos/nuevo/", views.activo_crear, name="activo_crear"),
    path("activos/<int:pk>/editar/", views.activo_editar, name="activo_editar"),
]
