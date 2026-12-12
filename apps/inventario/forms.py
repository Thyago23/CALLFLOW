"""Formularios del inventario: materiales y movimientos."""

from decimal import Decimal

from django import forms

from apps.core.concurrencia import ControlConcurrencia
from apps.core.forms import FormularioEstilizado, _estilizar

from .models import CategoriaMaterial, CompraSuministro, Material, MovimientoInventario

_CANTIDAD = {"min_value": Decimal("0.01"), "max_digits": 12, "decimal_places": 2}


class MaterialForm(ControlConcurrencia, FormularioEstilizado, forms.ModelForm):
    """SCRUM-25 · Registrar materiales de oficina."""

    categoria_nueva = forms.CharField(label="…o una categoría nueva", required=False, max_length=80,
                                      widget=forms.TextInput(attrs={"placeholder": "Ej.: Insumos de impresión"}))
    stock_inicial = forms.DecimalField(label="Stock inicial", required=False, min_value=Decimal("0"), max_digits=12,
                                       decimal_places=2, help_text="Se registra como una entrada «Stock inicial».")

    class Meta:
        model = Material
        fields = ["codigo", "nombre", "categoria", "unidad_medida", "stock_minimo", "descripcion"]
        labels = {"codigo": "Código", "nombre": "Nombre", "categoria": "Categoría", "unidad_medida": "Unidad",
                  "stock_minimo": "Stock mínimo", "descripcion": "Descripción"}
        help_texts = {"codigo": "Déjelo vacío para generarlo (MAT-0001…).",
                      "stock_minimo": "Al llegar a esta cantidad se avisa a los administradores."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["codigo"].required = False
        self.fields["categoria"].required = False
        self.fields["categoria"].queryset = CategoriaMaterial.objects.order_by("nombre")
        self.fields["categoria"].empty_label = "Seleccione…"
        if self.instance.pk:  # al editar, el stock solo cambia con movimientos
            del self.fields["stock_inicial"]
        _estilizar(self)

    def clean_codigo(self):
        codigo = (self.cleaned_data.get("codigo") or "").strip().upper()
        # Los códigos no se reutilizan, ni siquiera los de materiales eliminados (siguen en el historial).
        if codigo and Material.todos.filter(codigo=codigo).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(f"El código {codigo} ya se usó en otro material.")
        return codigo

    def clean_nombre(self):
        nombre = " ".join(self.cleaned_data["nombre"].split())
        repetido = Material.objects.filter(nombre__iexact=nombre).exclude(pk=self.instance.pk).first()
        if repetido:
            raise forms.ValidationError(f"Ya existe el material «{repetido.nombre}» ({repetido.codigo}).")
        return nombre

    def clean(self):
        datos = super().clean()
        if not datos.get("categoria") and not (datos.get("categoria_nueva") or "").strip():
            self.add_error("categoria", "Elija una categoría o escriba una nueva.")
        return datos


class MovimientoRapidoForm(FormularioEstilizado, forms.Form):
    """Entrada o salida de un material ya elegido (ventana rápida de la bodega)."""

    tipo = forms.ChoiceField(label="Tipo de movimiento", choices=MovimientoInventario.Tipo.choices, widget=forms.RadioSelect)
    cantidad = forms.DecimalField(label="Cantidad", **_CANTIDAD,
                                  widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "any", "min": "0"}))
    motivo = forms.CharField(label="Motivo", required=False, max_length=255,
                             widget=forms.TextInput(attrs={"placeholder": "Ej.: entrega al área de ventas", "autocomplete": "off"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _estilizar(self)
        self.fields["tipo"].widget.attrs["class"] = "btn-check"


class MovimientoForm(MovimientoRapidoForm):
    """SCRUM-26 · Entradas, salidas y ajustes."""

    material = forms.ModelChoiceField(label="Material", queryset=Material.objects.none(), empty_label="Seleccione…")
    field_order = ["material", "tipo", "cantidad", "motivo"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].queryset = Material.objects.filter(activo=True).select_related("categoria").order_by("nombre")
        self.fields["material"].label_from_instance = lambda m: f"{m.nombre} ({m.codigo})"
        self.fields["material"].widget.attrs.update({"class": "form-select", "aria-label": "Material"})


class CargarListaForm(FormularioEstilizado, forms.Form):
    """Lista de útiles llenada (Excel o PDF) para actualizar el inventario."""

    archivo = forms.FileField(label="Archivo de la lista", widget=forms.ClearableFileInput(attrs={"accept": ".xlsx,.xlsm,.pdf"}),
                              help_text="Excel (.xlsx) o PDF con el formato «Lista y control de útiles».")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _estilizar(self)

    def clean_archivo(self):
        archivo = self.cleaned_data["archivo"]
        if not (archivo.name or "").lower().endswith((".xlsx", ".xlsm", ".pdf")):
            raise forms.ValidationError("Suba la lista en Excel (.xlsx) o en PDF.")
        if archivo.size > 10 * 1024 * 1024:
            raise forms.ValidationError("El archivo supera los 10 MB.")
        return archivo


# --------------------------------------------------------------------------- compras y duración de suministros
_FECHA = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def _limitar_a_hoy(form):
    """El calendario del navegador no deja elegir días futuros."""
    from django.utils import timezone

    form.fields["fecha_compra"].widget.attrs["max"] = timezone.localdate().isoformat()


def _validar_fecha_compra(fecha):
    from django.utils import timezone

    if fecha and fecha > timezone.localdate():
        raise forms.ValidationError("La fecha de compra no puede ser futura.")
    if fecha and fecha.year < 2000:
        raise forms.ValidationError("Revise el año de la fecha de compra.")
    return fecha


class CompraForm(FormularioEstilizado, forms.Form):
    """Registrar la compra (pedido) de un suministro."""

    material = forms.ModelChoiceField(label="Material", queryset=Material.objects.none(), empty_label="Seleccione…")
    fecha_compra = forms.DateField(label="¿Cuándo se compró?", widget=_FECHA)
    cantidad = forms.DecimalField(label="Cantidad comprada", **_CANTIDAD,
                                  widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "any", "min": "0"}))
    proveedor = forms.CharField(label="Proveedor", required=False, max_length=120,
                                widget=forms.TextInput(attrs={"placeholder": "Ej.: Papelería Popular", "autocomplete": "off"}))
    observacion = forms.CharField(label="Observación", required=False, max_length=255,
                                  widget=forms.TextInput(attrs={"placeholder": "Ej.: factura 001-123", "autocomplete": "off"}))
    sumar_al_stock = forms.BooleanField(
        label="Sumar la cantidad al stock", required=False, initial=True,
        help_text="Desmárquelo solo para anotar compras pasadas que ya están contadas en el stock.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].queryset = Material.objects.filter(activo=True).select_related("categoria").order_by("nombre")
        self.fields["material"].label_from_instance = lambda m: f"{m.nombre} ({m.codigo})"
        _estilizar(self)
        _limitar_a_hoy(self)
        self.fields["material"].widget.attrs["class"] = "form-select"
        self.fields["sumar_al_stock"].widget.attrs["class"] = "form-check-input"

    def clean_fecha_compra(self):
        return _validar_fecha_compra(self.cleaned_data.get("fecha_compra"))


class CompraEditarForm(FormularioEstilizado, forms.ModelForm):
    """Corregir una compra. La cantidad solo se cambia si la compra no sumó al stock."""

    class Meta:
        model = CompraSuministro
        fields = ["fecha_compra", "cantidad", "proveedor", "observacion"]
        labels = {"fecha_compra": "¿Cuándo se compró?", "cantidad": "Cantidad comprada", "proveedor": "Proveedor",
                  "observacion": "Observación"}
        widgets = {"fecha_compra": _FECHA}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.movimiento_id:  # su entrada ya está en el libro de movimientos, que no se edita
            del self.fields["cantidad"]
        _estilizar(self)
        _limitar_a_hoy(self)

    def clean_fecha_compra(self):
        return _validar_fecha_compra(self.cleaned_data.get("fecha_compra"))

    def clean_cantidad(self):
        cantidad = self.cleaned_data.get("cantidad")
        if cantidad is not None and cantidad <= 0:
            raise forms.ValidationError("La cantidad comprada debe ser mayor que cero.")
        return cantidad


# --------------------------------------------------------------------------- planilla editable
_NUMERO_PLANILLA = {"min_value": Decimal("0"), "max_digits": 12, "decimal_places": 2,
                    "error_messages": {"invalid": "Escriba un número.", "min_value": "No puede ser negativo.",
                                       "max_decimal_places": "Máximo 2 decimales.", "required": "Escriba un número."}}


class FilaPlanillaForm(forms.Form):
    """Una fila de la planilla de la bodega (los mismos campos que el Excel «Lista y control de útiles»)."""

    categoria = forms.CharField(max_length=80, required=False)
    nombre = forms.CharField(max_length=120, required=False)
    unidad = forms.ChoiceField(choices=Material.Unidad.choices, error_messages={"invalid_choice": "Elija una unidad."})
    stock = forms.DecimalField(**_NUMERO_PLANILLA)
    minimo = forms.DecimalField(**_NUMERO_PLANILLA)
    stock_visto = forms.DecimalField(required=False, max_digits=12, decimal_places=2)
    # Columna «Comprado»: el día de la última compra, que se corrige desde la misma celda.
    fecha_compra = forms.DateField(required=False, error_messages={"invalid": "Escriba una fecha válida."})
    compra = forms.IntegerField(required=False)  # la compra que mostraba la pantalla (vacío: todavía no tenía)

    def clean_fecha_compra(self):
        return _validar_fecha_compra(self.cleaned_data.get("fecha_compra"))


class NuevaFilaPlanillaForm(FilaPlanillaForm):
    """Producto nuevo desde la planilla: el stock y el mínimo pueden quedar vacíos (cero)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stock"].required = False
        self.fields["minimo"].required = False


class CompraRapidaForm(FormularioEstilizado, forms.Form):
    """La ventana «Compré» de la planilla: la compra de un producto ya elegido."""

    cantidad = forms.DecimalField(label="Cantidad comprada", **_CANTIDAD,
                                  widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "any", "min": "0"}))
    fecha_compra = forms.DateField(label="¿Cuándo se compró?", widget=_FECHA)
    proveedor = forms.CharField(label="Proveedor (opcional)", required=False, max_length=120,
                                widget=forms.TextInput(attrs={"autocomplete": "off"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _estilizar(self)
        _limitar_a_hoy(self)

    def clean_fecha_compra(self):
        return _validar_fecha_compra(self.cleaned_data.get("fecha_compra"))
