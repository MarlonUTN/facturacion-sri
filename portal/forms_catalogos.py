from decimal import Decimal
from django import forms

from emisores.models import Emisor
from .models import Cliente, Producto

INPUT_CSS = (
    'w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm '
    'text-slate-900 shadow-sm placeholder:text-slate-400 '
    'focus:border-indigo-600 focus:outline-none focus:ring-2 focus:ring-indigo-600/20'
)


def validar_identificacion_sri(tipo_id: str, identificacion: str) -> str:
    valor = (identificacion or '').strip()
    if not valor:
        raise forms.ValidationError('La identificación es obligatoria.')
    if valor == '9999999999999':
        raise forms.ValidationError(
            'Consumidor Final (9999999999999) ya está disponible directamente al emitir una factura.'
        )

    if tipo_id == Cliente.TIPO_RUC:
        if len(valor) != 13 or not valor.isdigit():
            raise forms.ValidationError('El RUC debe tener exactamente 13 dígitos numéricos.')
        if valor.endswith('000'):
            raise forms.ValidationError('El RUC no puede terminar en 000.')
    elif tipo_id == Cliente.TIPO_CEDULA:
        if len(valor) != 10 or not valor.isdigit():
            raise forms.ValidationError('La cédula debe tener exactamente 10 dígitos numéricos.')
    else:
        if len(valor) < 3 or len(valor) > 20:
            raise forms.ValidationError('La identificación debe tener entre 3 y 20 caracteres.')

    return valor


class ClienteForm(forms.ModelForm):
    class Meta:
        model = Cliente
        fields = [
            'tipo_identificacion',
            'identificacion',
            'razon_social',
            'email',
            'direccion',
            'telefono',
            'activo',
        ]
        widgets = {
            'tipo_identificacion': forms.Select(attrs={'class': INPUT_CSS}),
            'identificacion': forms.TextInput(
                attrs={'class': INPUT_CSS + ' font-mono', 'placeholder': '1790012345001 o 1710034065'}
            ),
            'razon_social': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Nombres y Apellidos o Razón Social'}
            ),
            'email': forms.EmailInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'cliente@empresa.ec'}
            ),
            'direccion': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Dirección del cliente'}
            ),
            'telefono': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': '0991234567'}
            ),
        }

    def __init__(self, *args, emisor: Emisor, **kwargs):
        self.emisor = emisor
        super().__init__(*args, **kwargs)
        if not self.instance or not self.instance.pk:
            self.fields['activo'].initial = True

    def clean_razon_social(self):
        valor = (self.cleaned_data.get('razon_social') or '').strip()
        if not valor:
            raise forms.ValidationError('La Razón Social o nombre del cliente es obligatorio.')
        return valor

    def clean(self):
        cleaned = super().clean()
        tipo_id = cleaned.get('tipo_identificacion')
        identificacion_raw = cleaned.get('identificacion')

        if tipo_id and identificacion_raw is not None:
            try:
                identificacion = validar_identificacion_sri(tipo_id, identificacion_raw)
                cleaned['identificacion'] = identificacion
            except forms.ValidationError as exc:
                self.add_error('identificacion', exc)
                return cleaned

            qs = Cliente.objects.filter(emisor=self.emisor, identificacion=identificacion)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                self.add_error('identificacion', 'Ya tienes un cliente registrado con esta identificación.')

        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.emisor = self.emisor
        if commit:
            obj.save()
        return obj


class ProductoForm(forms.ModelForm):
    class Meta:
        model = Producto
        fields = [
            'codigo',
            'descripcion',
            'precio_unitario',
            'codigo_porcentaje_iva',
            'activo',
        ]
        labels = {
            'precio_unitario': 'Precio Unitario Base (sin IVA)',
            'codigo_porcentaje_iva': 'Tarifa de IVA SRI',
        }
        widgets = {
            'codigo': forms.TextInput(
                attrs={'class': INPUT_CSS + ' font-mono', 'placeholder': 'PROD-001'}
            ),
            'descripcion': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Suscripción Mensual POS / Producto'}
            ),
            'precio_unitario': forms.NumberInput(
                attrs={'class': INPUT_CSS + ' font-mono', 'step': '0.0001', 'min': '0.0001', 'placeholder': '25.00'}
            ),
            'codigo_porcentaje_iva': forms.Select(attrs={'class': INPUT_CSS}),
        }

    def __init__(self, *args, emisor: Emisor, **kwargs):
        self.emisor = emisor
        super().__init__(*args, **kwargs)
        if not self.instance or not self.instance.pk:
            self.fields['activo'].initial = True
            if emisor.regimen == Emisor.REGIMEN_RIMPE_NEGOCIO_POPULAR:
                self.fields['codigo_porcentaje_iva'].initial = Producto.IVA_0
            else:
                self.fields['codigo_porcentaje_iva'].initial = Producto.IVA_15

    def clean_codigo(self):
        codigo = (self.cleaned_data.get('codigo') or '').strip()
        if not codigo:
            raise forms.ValidationError('El código es obligatorio.')
        qs = Producto.objects.filter(emisor=self.emisor, codigo__iexact=codigo)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError('Ya tienes un producto o servicio con este código.')
        return codigo

    def clean_descripcion(self):
        valor = (self.cleaned_data.get('descripcion') or '').strip()
        if not valor:
            raise forms.ValidationError('La descripción es obligatoria.')
        return valor

    def clean_precio_unitario(self):
        precio = self.cleaned_data.get('precio_unitario')
        if precio is None or precio <= Decimal('0'):
            raise forms.ValidationError('El precio unitario debe ser mayor a 0.')
        return precio

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.emisor = self.emisor
        if commit:
            obj.save()
        return obj
