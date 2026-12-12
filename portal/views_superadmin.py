from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import TemplateView

from comprobantes.models import Comprobante
from emisores.models import Emisor

from .forms_superadmin import CrearEmisorSuperadminForm, EditarEmisorSuperadminForm
from .mixins import SuperadminRequiredMixin


def _queryset_emisores_con_metricas():
    return (
        Emisor.objects.select_related('usuario')
        .annotate(
            total_comprobantes=Count('comprobantes'),
            comprobantes_autorizados=Count(
                'comprobantes',
                filter=Q(comprobantes__estado=Comprobante.ESTADO_AUTORIZADO),
            ),
        )
        .order_by('-creado_en')
    )


class SuperadminDashboardView(SuperadminRequiredMixin, TemplateView):
    template_name = 'portal/superadmin/dashboard.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        todos = list(_queryset_emisores_con_metricas())

        q = (self.request.GET.get('q') or '').strip().lower()
        filtro_estado = (self.request.GET.get('estado') or '').strip()
        filtro_firma = (self.request.GET.get('firma') or '').strip()

        filtrados = todos
        if q:
            filtrados = [
                e for e in filtrados
                if q in e.ruc.lower()
                or q in (e.razon_social or '').lower()
                or q in (e.nombre_comercial or '').lower()
                or (e.usuario and (q in e.usuario.username.lower() or q in (e.usuario.email or '').lower()))
            ]
        if filtro_estado == 'activos':
            filtrados = [e for e in filtrados if e.activo]
        elif filtro_estado == 'suspendidos':
            filtrados = [e for e in filtrados if not e.activo]

        if filtro_firma in (
            Emisor.CERT_VIGENTE,
            Emisor.CERT_POR_VENCER,
            Emisor.CERT_VENCIDO,
            Emisor.CERT_SIN_SUBIR,
        ):
            filtrados = [e for e in filtrados if e.estado_certificado == filtro_firma]

        ctx.update({
            'emisores': filtrados,
            'q': self.request.GET.get('q', ''),
            'filtro_estado': filtro_estado,
            'filtro_firma': filtro_firma,
            'metricas': {
                'total_emisores': len(todos),
                'activos': sum(1 for e in todos if e.activo),
                'suspendidos': sum(1 for e in todos if not e.activo),
                'firmas_vigentes': sum(1 for e in todos if e.estado_certificado == Emisor.CERT_VIGENTE),
                'firmas_por_vencer': sum(1 for e in todos if e.estado_certificado == Emisor.CERT_POR_VENCER),
                'firmas_pendientes': sum(
                    1 for e in todos
                    if e.estado_certificado in (Emisor.CERT_SIN_SUBIR, Emisor.CERT_VENCIDO)
                ),
                'total_comprobantes': sum(e.total_comprobantes for e in todos),
                'comprobantes_autorizados': sum(e.comprobantes_autorizados for e in todos),
            },
        })
        return ctx


class SuperadminCrearEmisorView(SuperadminRequiredMixin, View):
    template_name = 'portal/superadmin/emisor_crear.html'

    def _contexto(self, request, form):
        return {
            'form': form,
            'area_activa': 'superadmin',
            'emisor_propio': getattr(request, 'emisor_propio', None),
        }

    def get(self, request):
        vincular_propio = request.GET.get('propio') == '1'
        initial = {'activo': True}
        if vincular_propio:
            initial['vincular_a_mi_usuario'] = True
        form = CrearEmisorSuperadminForm(superadmin_user=request.user, initial=initial)
        return render(request, self.template_name, self._contexto(request, form))

    def post(self, request):
        form = CrearEmisorSuperadminForm(request.POST, superadmin_user=request.user)
        if form.is_valid():
            emisor = form.guardar()
            if emisor.usuario_id == request.user.id:
                messages.success(
                    request,
                    f'Tu RUC {emisor.ruc} fue vinculado a tu cuenta. '
                    'Ahora puedes usar el botón superior para ir a tu Portal del Facturador y subir tu firma .p12.',
                )
            else:
                messages.success(
                    request,
                    f'Emisor {emisor.ruc} creado exitosamente para el usuario {emisor.usuario.username}.',
                )
            return redirect('portal:superadmin_dashboard')
        return render(request, self.template_name, self._contexto(request, form))


class SuperadminEditarEmisorView(SuperadminRequiredMixin, View):
    template_name = 'portal/superadmin/emisor_editar.html'

    def _obtener_emisor(self, emisor_id):
        return get_object_or_404(_queryset_emisores_con_metricas(), pk=emisor_id)

    def _contexto(self, request, emisor_obj, form):
        return {
            'emisor_obj': emisor_obj,
            'form': form,
            'area_activa': 'superadmin',
            'emisor_propio': getattr(request, 'emisor_propio', None),
        }

    def get(self, request, emisor_id):
        emisor_obj = self._obtener_emisor(emisor_id)
        form = EditarEmisorSuperadminForm(emisor=emisor_obj)
        return render(request, self.template_name, self._contexto(request, emisor_obj, form))

    def post(self, request, emisor_id):
        emisor_obj = self._obtener_emisor(emisor_id)
        form = EditarEmisorSuperadminForm(request.POST, emisor=emisor_obj)
        if form.is_valid():
            form.guardar()
            messages.success(request, f'Cuenta del emisor {emisor_obj.ruc} actualizada correctamente.')
            return redirect('portal:superadmin_dashboard')
        return render(request, self.template_name, self._contexto(request, emisor_obj, form))


class SuperadminToggleEstadoEmisorView(SuperadminRequiredMixin, View):
    def post(self, request, emisor_id):
        emisor_obj = get_object_or_404(Emisor, pk=emisor_id)
        emisor_obj.activo = not emisor_obj.activo
        emisor_obj.save(update_fields=['activo', 'actualizado_en'])

        emisor_refrescado = _queryset_emisores_con_metricas().get(pk=emisor_id)
        if request.headers.get('HX-Request') == 'true':
            return render(
                request,
                'portal/superadmin/_fila_emisor.html',
                {'e': emisor_refrescado},
            )

        estado_txt = 'activado' if emisor_obj.activo else 'suspendido'
        messages.success(request, f'El emisor {emisor_obj.ruc} ha sido {estado_txt}.')
        return redirect('portal:superadmin_dashboard')
