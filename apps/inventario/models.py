"""4.1 Módulo administrativo › Inventario de suministros."""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import models
from django.db.models import Q
from django.db.models.functions import Now

from apps.core.models import ModeloBase

CANTIDAD = {"max_digits": 12, "decimal_places": 2}


class CategoriaMaterial(ModeloBase):
    """Agrupa los materiales del inventario (papelería, limpieza…)."""
    nombre = models.CharField(max_length=80, unique=True)

    class Meta:
        verbose_name = "categoría de material"
        verbose_name_plural = "categorías de material"
        ordering = ["nombre"]

    def __str__(self):
        return self.nombre


class MaterialesVigentes(models.Manager):
    """Los materiales que siguen en el inventario: los eliminados no aparecen en ninguna pantalla ni reporte."""

    def get_queryset(self):
        return super().get_queryset().filter(eliminado_en__isnull=True)


class Material(ModeloBase):
    """
    Material de oficina con su código, stock actual y stock mínimo.
    Uno con historial no se borra de la base (sus movimientos son inmutables): al eliminarlo queda
    marcado con `eliminado_en` y desaparece del inventario, pero su historial se sigue viendo.
    """
    class Unidad(models.TextChoices):
        UNIDAD = "UNIDAD", "Unidad"
        CAJA = "CAJA", "Caja"
        PAQUETE = "PAQUETE", "Paquete"
        RESMA = "RESMA", "Resma"
        LITRO = "LITRO", "Litro"
        KILO = "KILO", "Kilogramo"
        # Unidades de la «Lista de útiles» que usa la oficina.
        FUNDA = "FUNDA", "Funda"
        GALON = "GALON", "Galón"
        ROLLO = "ROLLO", "Rollo"
        PAR = "PAR", "Par"

    codigo = models.CharField(max_length=30, unique=True)
    nombre = models.CharField(max_length=120)  # único entre los vigentes (ver constraints)
    categoria = models.ForeignKey(CategoriaMaterial, on_delete=models.PROTECT, related_name="materiales")
    unidad_medida = models.CharField(max_length=10, choices=Unidad.choices, default=Unidad.UNIDAD)
    stock_actual = models.DecimalField(
        **CANTIDAD, default=0, editable=False,
        help_text="Lo actualiza la base de datos con cada movimiento; no se edita directamente.",
    )
    stock_minimo = models.DecimalField(**CANTIDAD, default=0)
    descripcion = models.CharField(max_length=255, blank=True, default="")
    activo = models.BooleanField(default=True)
    eliminado_en = models.DateTimeField(null=True, blank=True, editable=False)
    eliminado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                      editable=False, related_name="+")

    objects = MaterialesVigentes()
    todos = models.Manager()  # incluye los eliminados (historial, auditoría)

    class Meta:
        verbose_name = "material"
        verbose_name_plural = "materiales"
        ordering = ["nombre"]
        base_manager_name = "todos"  # un movimiento de un material eliminado sigue mostrando su material
        constraints = [
            models.UniqueConstraint(fields=["nombre"], condition=Q(eliminado_en__isnull=True), name="material_nombre_unico_vigente"),
            models.CheckConstraint(condition=Q(stock_actual__gte=0), name="material_stock_no_negativo"),
            models.CheckConstraint(condition=Q(stock_minimo__gte=0), name="material_minimo_no_negativo"),
        ]

    def __str__(self):
        return f"{self.codigo} · {self.nombre}"

    @property
    def stock_bajo(self) -> bool:
        return self.stock_actual <= self.stock_minimo

    @property
    def nivel(self) -> str:
        """inactivo · agotado · bajo · ok (para colorear tarjetas y barras)."""
        if not self.activo:
            return "inactivo"
        if self.stock_actual <= 0:
            return "agotado"
        return "bajo" if self.stock_bajo else "ok"

    @property
    def _tope_barra(self):
        # La barra se llena al triple del mínimo: así el mínimo queda en el primer tercio.
        return self.stock_minimo * 3 if self.stock_minimo > 0 else None

    @property
    def nivel_porcentaje(self) -> int:
        tope = self._tope_barra
        if tope is None:
            return 100 if self.stock_actual > 0 else 0
        return int(min(100, self.stock_actual * 100 / tope))

    @property
    def minimo_porcentaje(self) -> int | None:
        return 33 if self._tope_barra is not None else None

    # Mismas reglas que las fórmulas de la «Lista y control de útiles» (Excel de la oficina).
    @property
    def estado_lista(self) -> str:
        """AGOTADO, REABASTECER u OK."""
        if self.stock_actual <= 0:
            return "AGOTADO"
        return "REABASTECER" if self.stock_actual <= self.stock_minimo else "OK"

    @property
    def cantidad_a_comprar(self):
        """Lo que falta para llegar al mínimo (nunca negativo)."""
        return max(self.stock_minimo - self.stock_actual, Decimal(0))


class MovimientoInventario(models.Model):
    """
    Libro de movimientos: inmutable. Un trigger aplica cada movimiento al stock del material,
    rechaza salidas mayores al stock disponible y notifica a los administradores si el
    material cae a su nivel mínimo. Para corregir un error se registra un ajuste.
    """

    class Tipo(models.TextChoices):
        ENTRADA = "ENTRADA", "Entrada"
        SALIDA = "SALIDA", "Salida"
        AJUSTE_POSITIVO = "AJUSTE_POSITIVO", "Ajuste positivo"
        AJUSTE_NEGATIVO = "AJUSTE_NEGATIVO", "Ajuste negativo"

    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="movimientos")
    tipo = models.CharField(max_length=16, choices=Tipo.choices)
    cantidad = models.DecimalField(**CANTIDAD)
    stock_resultante = models.DecimalField(**CANTIDAD, null=True, blank=True, editable=False)
    motivo = models.CharField(max_length=255, blank=True, default="")
    responsable = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    fecha = models.DateTimeField(db_default=Now())

    class Meta:
        verbose_name = "movimiento de inventario"
        verbose_name_plural = "movimientos de inventario"
        ordering = ["-fecha"]
        indexes = [models.Index(fields=["material", "-fecha"], name="movimiento_material_fecha_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(cantidad__gt=0), name="movimiento_cantidad_positiva"),
            models.CheckConstraint(condition=Q(tipo__in=["ENTRADA", "SALIDA", "AJUSTE_POSITIVO", "AJUSTE_NEGATIVO"]), name="movimiento_tipo_valido"),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} {self.cantidad} · {self.material}"

    @property
    def dia_compra(self):
        """Si es la entrada de una compra, el día de la compra (puede ser anterior al día en que se anotó)."""
        try:
            return self.compra.fecha_compra
        except ObjectDoesNotExist:
            return None


class CompraSuministro(ModeloBase):
    """
    Compra (pedido) de un suministro. Sirve para saber cuánto dura cada material:
    una compra dura desde su fecha hasta la del siguiente pedido del mismo material.
    Si la compra sumó al stock, queda enlazada a su movimiento de entrada; las compras
    pasadas que se anotan solo como historial no tienen movimiento.
    """

    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="compras")
    fecha_compra = models.DateField()
    cantidad = models.DecimalField(**CANTIDAD)
    proveedor = models.CharField(max_length=120, blank=True, default="")
    observacion = models.CharField(max_length=255, blank=True, default="")
    movimiento = models.OneToOneField(MovimientoInventario, on_delete=models.PROTECT, null=True, blank=True,
                                      related_name="compra")
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name="+")

    class Meta:
        verbose_name = "compra de suministro"
        verbose_name_plural = "compras de suministros"
        ordering = ["-fecha_compra", "-pk"]
        indexes = [models.Index(fields=["material", "fecha_compra"], name="compra_material_fecha_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(cantidad__gt=0), name="compra_cantidad_positiva"),
        ]

    def __str__(self):
        return f"Compra {self.fecha_compra:%d/%m/%Y} · {self.material}"
