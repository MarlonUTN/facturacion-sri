from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import LoginView, LogoutView
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views import View
from django.views.generic import TemplateView

from .mixins import EmisorRequiredMixin, obtener_emisor_de_usuario


class RaizRedirectView(View):
    """
    Punto de entrada principal (`/`):
    - No autenticado -> `/login/`
    - Superadmin -> `/panel/`
    - Usuario Facturador -> `/portal/`
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect('portal:login')
        if request.user.is_superuser:
            return redirect('portal:superadmin_dashboard')
        return redirect('portal:dashboard')


class PortalLoginView(LoginView):
    template_name = 'portal/auth/login.html'
    redirect_authenticated_user = True

    def get_success_url(self):
        next_url = self.get_redirect_url()
        if next_url:
            return next_url
        if self.request.user.is_superuser:
            return str(reverse_lazy('portal:superadmin_dashboard'))
        return str(reverse_lazy('portal:dashboard'))


class PortalLogoutView(LogoutView):
    next_page = reverse_lazy('portal:login')


class CambiarPasswordView(LoginRequiredMixin, View):
    template_name = 'portal/auth/cambiar_password.html'

    def _contexto_base(self, request, form):
        emisor = obtener_emisor_de_usuario(request.user)
        area = 'superadmin' if request.user.is_superuser and not emisor else 'portal'
        return {
            'form': form,
            'emisor': emisor,
            'emisor_propio': emisor,
            'area_activa': area,
        }

    def get(self, request):
        form = PasswordChangeForm(user=request.user)
        return render(request, self.template_name, self._contexto_base(request, form))

    def post(self, request):
        form = PasswordChangeForm(user=request.user, data=request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            messages.success(request, 'Tu contraseña ha sido actualizada correctamente.')
            return redirect('portal:raiz')
        return render(request, self.template_name, self._contexto_base(request, form))


class CuentaSuspendidaView(EmisorRequiredMixin, TemplateView):
    template_name = 'portal/auth/suspendida.html'
    permitir_emisor_suspendido = True

    def dispatch(self, request, *args, **kwargs):
        respuesta = super().dispatch(request, *args, **kwargs)
        if hasattr(request, 'emisor') and request.emisor.activo:
            return redirect('portal:dashboard')
        return respuesta
