from django import forms
from django.contrib.auth import get_user_model
from django.db import transaction

from emisores.models import Emisor

User = get_user_model()

INPUT_CSS = (
    'w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm '
    'text-slate-900 shadow-sm placeholder:text-slate-400 '
    'focus:border-indigo-600 focus:outline-none focus:ring-2 focus:ring-indigo-600/20'
)


def validar_formato_ruc(ruc: str) -> str:
    valor = (ruc or '').strip()
    if len(valor) != 13 or not valor.isdigit():
        raise forms.ValidationError('El RUC debe contener exactamente 13 dígitos numéricos.')
    if valor.endswith('000'):
        raise forms.ValidationError('Los últimos 3 dígitos del RUC no pueden ser 000 (ej. usa 001).')
    provincia = int(valor[:2])
    if not (1 <= provincia <= 24 or provincia == 30):
        raise forms.ValidationError('Los dos primeros dígitos del RUC no corresponden a una provincia válida.')
    return valor


class CrearEmisorSuperadminForm(forms.Form):
    vincular_a_mi_usuario = forms.BooleanField(
        required=False,
        label='Vincular este RUC a mi propia cuenta Superadmin (para alternar entre paneles)',
    )
    email = forms.EmailField(
        required=False,
        label='Correo electrónico del usuario',
        widget=forms.EmailInput(attrs={'class': INPUT_CSS, 'placeholder': 'cliente@empresa.ec'}),
    )
    username = forms.CharField(
        required=False,
        max_length=150,
        label='Usuario (opcional, si lo dejas vacío se usará el correo)',
        widget=forms.TextInput(attrs={'class': INPUT_CSS, 'placeholder': 'cliente@empresa.ec'}),
    )
    password_inicial = forms.CharField(
        required=False,
        min_length=8,
        label='Contraseña inicial',
        widget=forms.PasswordInput(
            render_value=True,
            attrs={'class': INPUT_CSS, 'placeholder': 'Mínimo 8 caracteres'},
        ),
    )
    ruc = forms.CharField(
        max_length=13,
        min_length=13,
        label='RUC del Emisor (Fijo / Bloqueado para el usuario)',
        widget=forms.TextInput(
            attrs={
                'class': INPUT_CSS + ' font-mono tracking-wider',
                'placeholder': '1790012345001',
                'maxlength': '13',
            }
        ),
    )
    razon_social = forms.CharField(
        required=False,
        max_length=300,
        label='Razón Social / Nombre referencia inicial',
        widget=forms.TextInput(
            attrs={'class': INPUT_CSS, 'placeholder': 'Ej. COMERCIAL EJEMPLO S.A.S.'}
        ),
    )
    activo = forms.BooleanField(
        required=False,
        initial=True,
        label='Emisor activo (habilitado para configurar y facturar)',
    )

    def __init__(self, *args, superadmin_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.superadmin_user = superadmin_user
        self.puede_vincular_propio = bool(
            superadmin_user
            and superadmin_user.is_superuser
            and not Emisor.objects.filter(usuario=superadmin_user).exists()
        )
        if not self.puede_vincular_propio:
            self.fields.pop('vincular_a_mi_usuario', None)

    def clean_ruc(self):
        ruc = validar_formato_ruc(self.cleaned_data.get('ruc'))
        if Emisor.objects.filter(ruc=ruc).exists():
            raise forms.ValidationError('Ya existe un emisor registrado con este RUC.')
        return ruc

    def clean(self):
        cleaned = super().clean()
        vincular_propio = cleaned.get('vincular_a_mi_usuario', False) and self.puede_vincular_propio

        if not vincular_propio:
            email = (cleaned.get('email') or '').strip().lower()
            username = (cleaned.get('username') or '').strip() or email
            password = cleaned.get('password_inicial') or ''

            if not email:
                self.add_error('email', 'Ingresa el correo electrónico para la cuenta del cliente.')
            elif User.objects.filter(email__iexact=email).exists():
                self.add_error('email', 'Ya existe un usuario con este correo electrónico.')

            if not username:
                self.add_error('username', 'Ingresa un nombre de usuario o correo.')
            elif User.objects.filter(username__iexact=username).exists():
                self.add_error('username', 'Este nombre de usuario ya está en uso.')

            if len(password) < 8:
                self.add_error('password_inicial', 'La contraseña inicial debe tener al menos 8 caracteres.')

            cleaned['email'] = email
            cleaned['username'] = username

        return cleaned

    @transaction.atomic
    def guardar(self) -> Emisor:
        vincular_propio = (
            self.cleaned_data.get('vincular_a_mi_usuario', False)
            and self.puede_vincular_propio
        )
        if vincular_propio:
            usuario = self.superadmin_user
            email_contacto = usuario.email or ''
        else:
            usuario = User.objects.create_user(
                username=self.cleaned_data['username'],
                email=self.cleaned_data['email'],
                password=self.cleaned_data['password_inicial'],
            )
            email_contacto = self.cleaned_data['email']

        emisor = Emisor.objects.create(
            usuario=usuario,
            ruc=self.cleaned_data['ruc'],
            razon_social=(self.cleaned_data.get('razon_social') or '').strip(),
            email_contacto=email_contacto,
            activo=bool(self.cleaned_data.get('activo')),
        )
        emisor.obtener_o_crear_punto_emision_principal()
        return emisor


class EditarEmisorSuperadminForm(forms.Form):
    razon_social = forms.CharField(
        required=False,
        max_length=300,
        label='Razón Social',
        widget=forms.TextInput(attrs={'class': INPUT_CSS}),
    )
    email = forms.EmailField(
        required=False,
        label='Correo de acceso del usuario',
        widget=forms.EmailInput(attrs={'class': INPUT_CSS, 'placeholder': 'usuario@empresa.ec'}),
    )
    username = forms.CharField(
        required=False,
        max_length=150,
        label='Nombre de usuario web',
        widget=forms.TextInput(attrs={'class': INPUT_CSS, 'placeholder': 'usuario_web'}),
    )
    nueva_password = forms.CharField(
        required=False,
        min_length=8,
        label='Nueva contraseña (dejar en blanco para mantener la actual)',
        widget=forms.PasswordInput(
            attrs={'class': INPUT_CSS, 'placeholder': 'Solo si deseas resetear o asignar clave'}
        ),
    )
    activo = forms.BooleanField(
        required=False,
        label='Emisor activo (si se desmarca queda Suspendido y no puede emitir por Web ni API)',
    )

    def __init__(self, *args, emisor: Emisor, **kwargs):
        self.emisor = emisor
        self.usuario_actual = emisor.usuario
        initial = kwargs.setdefault('initial', {})
        initial.setdefault('razon_social', emisor.razon_social)
        initial.setdefault('activo', emisor.activo)
        if self.usuario_actual:
            initial.setdefault('email', self.usuario_actual.email)
            initial.setdefault('username', self.usuario_actual.username)
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        email = (cleaned.get('email') or '').strip().lower()
        username = (cleaned.get('username') or '').strip()
        nueva_password = cleaned.get('nueva_password') or ''

        if self.usuario_actual:
            if not username:
                self.add_error('username', 'El nombre de usuario no puede quedar vacío.')
            elif User.objects.filter(username__iexact=username).exclude(pk=self.usuario_actual.pk).exists():
                self.add_error('username', 'Otro usuario ya utiliza este nombre de usuario.')

            if email and User.objects.filter(email__iexact=email).exclude(pk=self.usuario_actual.pk).exists():
                self.add_error('email', 'Otro usuario ya utiliza este correo electrónico.')
        else:
            # Emisor legacy (solo API, ej. POS): si el superadmin llena usuario/correo, crea acceso web
            if email or username or nueva_password:
                username_efectivo = username or email
                if not email:
                    self.add_error('email', 'Indica un correo para crearle acceso web a este emisor.')
                elif User.objects.filter(email__iexact=email).exists():
                    self.add_error('email', 'Ya existe un usuario con este correo.')

                if not username_efectivo:
                    self.add_error('username', 'Indica un nombre de usuario.')
                elif User.objects.filter(username__iexact=username_efectivo).exists():
                    self.add_error('username', 'Ya existe un usuario con este nombre.')

                if len(nueva_password) < 8:
                    self.add_error('nueva_password', 'Define una contraseña inicial de al menos 8 caracteres.')
                cleaned['username'] = username_efectivo

        cleaned['email'] = email
        return cleaned

    @transaction.atomic
    def guardar(self) -> Emisor:
        email = self.cleaned_data.get('email', '')
        username = self.cleaned_data.get('username', '')
        nueva_password = self.cleaned_data.get('nueva_password', '')

        if self.usuario_actual:
            self.usuario_actual.username = username
            self.usuario_actual.email = email
            if nueva_password:
                self.usuario_actual.set_password(nueva_password)
            self.usuario_actual.save()
        elif email and username and nueva_password:
            nuevo_usuario = User.objects.create_user(
                username=username,
                email=email,
                password=nueva_password,
            )
            self.emisor.usuario = nuevo_usuario
            if not self.emisor.email_contacto:
                self.emisor.email_contacto = email

        self.emisor.razon_social = (self.cleaned_data.get('razon_social') or '').strip()
        self.emisor.activo = bool(self.cleaned_data.get('activo'))
        self.emisor.save()
        return self.emisor
