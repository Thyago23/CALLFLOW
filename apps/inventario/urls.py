from django.urls import path

from . import views

app_name = "inventario"

urlpatterns = [
    path("", views.materiales, name="materiales"),
    path("materiales/nuevo/", views.material_crear, name="material_crear"),
    path("materiales/<int:pk>/", views.material_detalle, name="material_detalle"),
    path("materiales/<int:pk>/editar/", views.material_editar, name="material_editar"),
    path("materiales/<int:pk>/estado/", views.material_estado, name="material_estado"),
    path("materiales/<int:pk>/eliminar/", views.material_eliminar, name="material_eliminar"),
    path("movimientos/", views.movimientos, name="movimientos"),
    path("movimientos/nuevo/", views.movimiento_crear, name="movimiento_crear"),
    path("materiales/<int:pk>/movimiento/", views.movimiento_rapido, name="movimiento_rapido"),
    path("lista/descargar/<str:formato>/", views.lista_descargar, name="lista_descargar"),
    path("lista/cargar/", views.lista_cargar, name="lista_cargar"),
    path("planilla/<int:pk>/", views.planilla_guardar, name="planilla_guardar"),
    path("planilla/agregar/", views.planilla_agregar, name="planilla_agregar"),
    path("materiales/<int:pk>/compra/", views.compra_rapida, name="compra_rapida"),
    path("compras/", views.compras, name="compras"),
    path("compras/nueva/", views.compra_crear, name="compra_crear"),
    path("compras/<int:pk>/editar/", views.compra_editar, name="compra_editar"),
    path("compras/<int:pk>/eliminar/", views.compra_eliminar, name="compra_eliminar"),
    path("compras/descargar/<str:formato>/", views.compras_descargar, name="compras_descargar"),
]
