from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

from emisores.models import Emisor


def obtener_emisor_de_usuario(user):
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    if not hasattr(user, '_emisor_cache'):
        user._emisor_cache = Emisor.objects.filter(usuario=user).first()
    return user._emisor_cache


class SuperadminRequiredMixin(LoginRequiredMixin):
    """Restringe el acceso exclusivamente a cuentas con is_superuser=True."""

    area_activa = 'superadmin'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not request.user.is_superuser:
            raise PermissionDenied('Acceso restringido al Superadministrador.')
        request.emisor_propio = obtener_emisor_de_usuario(request.user)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['area_activa'] = self.area_activa
        ctx['emisor_propio'] = getattr(self.request, 'emisor_propio', None)
        return ctx


class EmisorRequiredMixin(LoginRequiredMixin):
    """
    Asegura aislamiento estricto Multi-Tenant: el usuario autenticado debe tener
    un Emisor asociado y activo (a menos que la vista permita mostrar el aviso de suspension).
    """

    area_activa = 'portal'
    permitir_emisor_suspendido = False

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        emisor = obtener_emisor_de_usuario(request.user)
        if emisor is None:
            if request.user.is_superuser:
                messages.info(
                    request,
                    'Tu cuenta Superadmin aún no tiene un RUC vinculado. '
                    'Puedes asignarte tu propio RUC desde este panel para alternar al Facturador.',
                )
                return redirect('portal:superadmin_dashboard')
            raise PermissionDenied('Tu usuario no tiene un Emisor/RUC asignado.')

        request.emisor = emisor
        request.emisor_propio = emisor

        if not emisor.activo and not self.permitir_emisor_suspendido:
            return redirect('portal:cuenta_suspendida')

        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['area_activa'] = self.area_activa
        ctx['emisor'] = self.request.emisor
        ctx['emisor_propio'] = self.request.emisor
        return ctx
