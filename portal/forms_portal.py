from django import forms

from comprobantes.models import Comprobante
from emisores.models import Emisor, Establecimiento, PuntoEmision
from emisores.services import LogoInvalidoError, procesar_logo_emisor

INPUT_CSS = (
    'w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm '
    'text-slate-900 shadow-sm placeholder:text-slate-400 '
    'focus:border-indigo-600 focus:outline-none focus:ring-2 focus:ring-indigo-600/20'
)
SELECT_CSS = INPUT_CSS


class ConfiguracionFiscalForm(forms.ModelForm):
    """
    Edita los datos tributarios del Emisor.
    SEGURIDAD: `ruc` NO forma parte de `fields`, por lo que es inmutable
    para el usuario facturador incluso ante manipulacion del POST.
    """

    logo_archivo = forms.FileField(
        required=False,
        label='Logo del negocio (PNG, JPG o WEBP)',
        widget=forms.ClearableFileInput(
            attrs={
                'accept': 'image/png,image/jpeg,image/webp',
                'class': (
                    'block w-full text-sm text-slate-600 '
                    'file:mr-4 file:rounded-lg file:border-0 file:bg-indigo-50 '
                    'file:px-4 file:py-2 file:text-sm file:font-semibold '
                    'file:text-indigo-700 hover:file:bg-indigo-100'
                ),
            }
        ),
    )
    eliminar_logo = forms.BooleanField(
        required=False,
        label='Eliminar logo actual',
    )

    class Meta:
        model = Emisor
        fields = [
            'razon_social',
            'nombre_comercial',
            'direccion_matriz',
            'email_contacto',
            'telefono',
            'obligado_contabilidad',
            'contribuyente_especial',
            'regimen',
            'ambiente',
        ]
        widgets = {
            'razon_social': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Razón Social tal como consta en el RUC'}
            ),
            'nombre_comercial': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Nombre comercial (opcional)'}
            ),
            'direccion_matriz': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Dirección completa de la matriz'}
            ),
            'email_contacto': forms.EmailInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'facturacion@tunegocio.ec (para respuestas de clientes)'}
            ),
            'telefono': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': '0991234567'}
            ),
            'contribuyente_especial': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Nro. de resolución (solo si aplica)'}
            ),
            'regimen': forms.Select(attrs={'class': SELECT_CSS}),
            'ambiente': forms.Select(attrs={'class': SELECT_CSS}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['razon_social'].required = True
        self.fields['direccion_matriz'].required = True
        self._logo_procesado = None

    def clean_razon_social(self):
        valor = (self.cleaned_data.get('razon_social') or '').strip()
        if not valor:
            raise forms.ValidationError('La Razón Social es obligatoria para facturar ante el SRI.')
        return valor

    def clean_direccion_matriz(self):
        valor = (self.cleaned_data.get('direccion_matriz') or '').strip()
        if not valor:
            raise forms.ValidationError('La Dirección Matriz es obligatoria para facturar ante el SRI.')
        return valor

    def clean_logo_archivo(self):
        archivo = self.cleaned_data.get('logo_archivo')
        if not archivo:
            return None
        try:
            self._logo_procesado = procesar_logo_emisor(archivo.read())
        except LogoInvalidoError as exc:
            raise forms.ValidationError(str(exc))
        return archivo

    def save(self, commit=True):
        emisor = super().save(commit=False)
        if self.cleaned_data.get('eliminar_logo'):
            emisor.logo_bytes = None
            emisor.logo_mime_type = ''
        if self._logo_procesado is not None:
            emisor.logo_bytes, emisor.logo_mime_type = self._logo_procesado

        if commit:
            emisor.save()
            # Si el establecimiento principal aun tenia direccion placeholder, la sincroniza
            Establecimiento.objects.filter(
                emisor=emisor,
                codigo=emisor.codigo_establecimiento,
                direccion='Dirección Matriz',
            ).update(direccion=emisor.direccion_matriz)
        return emisor


class SubirCertificadoPortalForm(forms.Form):
    archivo_p12 = forms.FileField(
        label='Archivo de firma electrónica (.p12 o .pfx)',
        widget=forms.FileInput(
            attrs={
                'accept': '.p12,.pfx,application/x-pkcs12',
                'class': (
                    'block w-full text-sm text-slate-600 '
                    'file:mr-4 file:rounded-lg file:border-0 file:bg-indigo-50 '
                    'file:px-4 file:py-2 file:text-sm file:font-semibold '
                    'file:text-indigo-700 hover:file:bg-indigo-100'
                ),
            }
        ),
    )
    password = forms.CharField(
        label='Contraseña de la firma electrónica',
        strip=False,
        widget=forms.PasswordInput(
            attrs={'class': INPUT_CSS, 'placeholder': 'Contraseña de tu certificado .p12'}
        ),
    )

    def clean_archivo_p12(self):
        archivo = self.cleaned_data['archivo_p12']
        nombre = (archivo.name or '').lower()
        if not nombre.endswith(('.p12', '.pfx')):
            raise forms.ValidationError('El archivo debe tener extensión .p12 o .pfx.')
        if archivo.size > 10 * 1024 * 1024:
            raise forms.ValidationError('El archivo supera el tamaño máximo de 10 MB.')
        return archivo


class EstablecimientoForm(forms.ModelForm):
    class Meta:
        model = Establecimiento
        fields = ['codigo', 'nombre', 'direccion', 'activo']
        widgets = {
            'codigo': forms.TextInput(
                attrs={'class': INPUT_CSS + ' font-mono', 'placeholder': '001', 'maxlength': '3'}
            ),
            'nombre': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Matriz / Sucursal Norte'}
            ),
            'direccion': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Dirección completa del establecimiento'}
            ),
        }

    def __init__(self, *args, emisor: Emisor, **kwargs):
        self.emisor = emisor
        super().__init__(*args, **kwargs)

    def clean_codigo(self):
        codigo = (self.cleaned_data.get('codigo') or '').strip().zfill(3)
        if len(codigo) != 3 or not codigo.isdigit() or codigo == '000':
            raise forms.ValidationError('Ingresa un código de 3 dígitos válido (ej. 001, 002).')
        qs = Establecimiento.objects.filter(emisor=self.emisor, codigo=codigo)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError(f'Ya tienes registrado el establecimiento {codigo}.')
        return codigo

    def clean_activo(self):
        activo = bool(self.cleaned_data.get('activo'))
        if not activo and self.instance and self.instance.pk:
            otros_activos = (
                Establecimiento.objects.filter(emisor=self.emisor, activo=True)
                .exclude(pk=self.instance.pk)
                .exists()
            )
            if not otros_activos:
                raise forms.ValidationError('Debes mantener al menos un establecimiento activo.')
        return activo

    def save(self, commit=True):
        estab = super().save(commit=False)
        estab.emisor = self.emisor
        if commit:
            estab.save()
        return estab


class PuntoEmisionForm(forms.ModelForm):
    class Meta:
        model = PuntoEmision
        fields = [
            'establecimiento',
            'codigo',
            'descripcion',
            'secuencial_siguiente',
            'secuencial_nota_credito_siguiente',
            'es_principal',
            'activo',
        ]
        labels = {
            'secuencial_siguiente': 'Próximo secuencial Factura',
            'secuencial_nota_credito_siguiente': 'Próximo secuencial Nota de Crédito',
            'es_principal': 'Usar como punto de emisión principal (por defecto)',
        }
        widgets = {
            'establecimiento': forms.Select(attrs={'class': SELECT_CSS}),
            'codigo': forms.TextInput(
                attrs={'class': INPUT_CSS + ' font-mono', 'placeholder': '001', 'maxlength': '3'}
            ),
            'descripcion': forms.TextInput(
                attrs={'class': INPUT_CSS, 'placeholder': 'Caja Principal / Facturación Web'}
            ),
            'secuencial_siguiente': forms.NumberInput(
                attrs={'class': INPUT_CSS + ' font-mono', 'min': '1'}
            ),
            'secuencial_nota_credito_siguiente': forms.NumberInput(
                attrs={'class': INPUT_CSS + ' font-mono', 'min': '1'}
            ),
        }

    def __init__(self, *args, emisor: Emisor, **kwargs):
        self.emisor = emisor
        super().__init__(*args, **kwargs)
        self.fields['establecimiento'].queryset = Establecimiento.objects.filter(
            emisor=emisor
        ).order_by('codigo')
        self.fields['secuencial_nota_credito_siguiente'].required = False

    def clean_codigo(self):
        codigo = (self.cleaned_data.get('codigo') or '').strip().zfill(3)
        if len(codigo) != 3 or not codigo.isdigit() or codigo == '000':
            raise forms.ValidationError('Ingresa un código de 3 dígitos válido (ej. 001, 002).')
        return codigo

    def clean(self):
        cleaned = super().clean()
        estab = cleaned.get('establecimiento')
        codigo = cleaned.get('codigo')
        secuencial = cleaned.get('secuencial_siguiente')
        secuencial_nc = cleaned.get('secuencial_nota_credito_siguiente')
        if secuencial_nc is None:
            if self.instance and self.instance.pk:
                secuencial_nc = self.instance.secuencial_nota_credito_siguiente
            else:
                secuencial_nc = 1
            cleaned['secuencial_nota_credito_siguiente'] = secuencial_nc
        activo = bool(cleaned.get('activo'))

        if estab and estab.emisor_id != self.emisor.id:
            self.add_error('establecimiento', 'Establecimiento inválido.')
            return cleaned

        if estab and codigo:
            qs = PuntoEmision.objects.filter(establecimiento=estab, codigo=codigo)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                self.add_error(
                    'codigo',
                    f'Ya existe el punto de emisión {codigo} en el establecimiento {estab.codigo}.',
                )

            if secuencial is not None:
                if secuencial < 1 or secuencial > 999999999:
                    self.add_error(
                        'secuencial_siguiente',
                        'El secuencial debe estar entre 1 y 999999999.',
                    )
                else:
                    existentes = Comprobante.objects.filter(
                        emisor=self.emisor,
                        tipo_comprobante=Comprobante.TIPO_FACTURA,
                        codigo_establecimiento=estab.codigo,
                        codigo_punto_emision=codigo,
                    ).values_list('secuencial', flat=True)
                    max_emitido = max(
                        (int(s) for s in existentes if s and s.isdigit()),
                        default=0,
                    )
                    if max_emitido > 0 and secuencial <= max_emitido:
                        min_valido = str(max_emitido + 1).zfill(9)
                        self.add_error(
                            'secuencial_siguiente',
                            f'Ya existen facturas emitidas en la serie {estab.codigo}-{codigo} '
                            f'hasta el secuencial {str(max_emitido).zfill(9)}. '
                            f'El próximo secuencial debe ser {min_valido} o superior.',
                        )

            if secuencial_nc is not None:
                if secuencial_nc < 1 or secuencial_nc > 999999999:
                    self.add_error(
                        'secuencial_nota_credito_siguiente',
                        'El secuencial de Nota de Crédito debe estar entre 1 y 999999999.',
                    )
                else:
                    existentes_nc = Comprobante.objects.filter(
                        emisor=self.emisor,
                        tipo_comprobante=Comprobante.TIPO_NOTA_CREDITO,
                        codigo_establecimiento=estab.codigo,
                        codigo_punto_emision=codigo,
                    ).values_list('secuencial', flat=True)
                    max_nc = max(
                        (int(s) for s in existentes_nc if s and s.isdigit()),
                        default=0,
                    )
                    if max_nc > 0 and secuencial_nc <= max_nc:
                        min_nc_valido = str(max_nc + 1).zfill(9)
                        self.add_error(
                            'secuencial_nota_credito_siguiente',
                            f'Ya existen notas de crédito emitidas en la serie {estab.codigo}-{codigo} '
                            f'hasta el secuencial {str(max_nc).zfill(9)}. '
                            f'El próximo secuencial debe ser {min_nc_valido} o superior.',
                        )

        if not activo and self.instance and self.instance.pk:
            otros_activos = (
                PuntoEmision.objects.filter(
                    establecimiento__emisor=self.emisor,
                    activo=True,
                )
                .exclude(pk=self.instance.pk)
                .exists()
            )
            if not otros_activos:
                self.add_error('activo', 'Debes mantener al menos un punto de emisión activo.')

        return cleaned
