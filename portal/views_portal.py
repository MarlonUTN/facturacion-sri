from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import TemplateView

from comprobantes.models import Comprobante
from emisores.models import Establecimiento, PuntoEmision
from emisores.services import CertificadoInvalidoError

from .forms_portal import (
    ConfiguracionFiscalForm,
    EstablecimientoForm,
    PuntoEmisionForm,
    SubirCertificadoPortalForm,
)
from .mixins import EmisorRequiredMixin


class PortalDashboardView(EmisorRequiredMixin, TemplateView):
    template_name = 'portal/facturador/dashboard.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        emisor = self.request.emisor
        punto_principal = emisor.obtener_o_crear_punto_emision_principal()

        agregados = Comprobante.objects.filter(emisor=emisor).aggregate(
            total=Count('id'),
            autorizados=Count(
                'id',
                filter=Q(
                    estado=Comprobante.ESTADO_AUTORIZADO,
                    tipo_comprobante=Comprobante.TIPO_FACTURA,
                ),
            ),
            notas_credito_autorizadas=Count(
                'id',
                filter=Q(
                    estado=Comprobante.ESTADO_AUTORIZADO,
                    tipo_comprobante=Comprobante.TIPO_NOTA_CREDITO,
                ),
            ),
            con_error=Count(
                'id',
                filter=Q(estado__in=[Comprobante.ESTADO_ERROR, Comprobante.ESTADO_NO_AUTORIZADO]),
            ),
            monto_autorizado=Sum(
                'importe_total',
                filter=Q(
                    estado=Comprobante.ESTADO_AUTORIZADO,
                    tipo_comprobante=Comprobante.TIPO_FACTURA,
                ),
            ),
            monto_notas_credito=Sum(
                'importe_total',
                filter=Q(
                    estado=Comprobante.ESTADO_AUTORIZADO,
                    tipo_comprobante=Comprobante.TIPO_NOTA_CREDITO,
                ),
            ),
        )

        ultimos_comprobantes = (
            Comprobante.objects.filter(emisor=emisor)
            .order_by('-creado_en')[:5]
        )

        monto_facturado = agregados['monto_autorizado'] or 0
        monto_nc = agregados['monto_notas_credito'] or 0

        ctx.update({
            'nav_seccion': 'dashboard',
            'punto_principal': punto_principal,
            'pendientes_onboarding': emisor.requisitos_pendientes_emision(),
            'resumen': {
                'total': agregados['total'] or 0,
                'autorizados': agregados['autorizados'] or 0,
                'notas_credito_autorizadas': agregados['notas_credito_autorizadas'] or 0,
                'con_error': agregados['con_error'] or 0,
                'monto_autorizado': monto_facturado,
                'monto_notas_credito': monto_nc,
                'monto_neto': monto_facturado - monto_nc,
            },
            'ultimos_comprobantes': ultimos_comprobantes,
        })
        return ctx


def _armar_contexto_configuracion(
    request,
    *,
    form_fiscal=None,
    form_certificado=None,
    form_establecimiento=None,
    form_punto=None,
):
    emisor = request.emisor
    emisor.obtener_o_crear_punto_emision_principal()
    establecimientos = (
        Establecimiento.objects.filter(emisor=emisor)
        .prefetch_related('puntos_emision')
        .order_by('codigo')
    )
    return {
        'area_activa': 'portal',
        'nav_seccion': 'configuracion',
        'emisor': emisor,
        'emisor_propio': emisor,
        'pendientes_onboarding': emisor.requisitos_pendientes_emision(),
        'establecimientos': establecimientos,
        'form_fiscal': form_fiscal or ConfiguracionFiscalForm(instance=emisor),
        'form_certificado': form_certificado or SubirCertificadoPortalForm(),
        'form_establecimiento': form_establecimiento or EstablecimientoForm(emisor=emisor),
        'form_punto': form_punto or PuntoEmisionForm(emisor=emisor),
    }


class ConfiguracionFiscalView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/configuracion.html'

    def get(self, request):
        return render(request, self.template_name, _armar_contexto_configuracion(request))

    def post(self, request):
        form_fiscal = ConfiguracionFiscalForm(
            request.POST,
            request.FILES,
            instance=request.emisor,
        )
        if form_fiscal.is_valid():
            form_fiscal.save()
            messages.success(request, 'Datos fiscales actualizados correctamente.')
            return redirect('portal:configuracion')

        messages.error(request, 'Revisa los campos marcados en el formulario de datos fiscales.')
        return render(
            request,
            self.template_name,
            _armar_contexto_configuracion(request, form_fiscal=form_fiscal),
        )


class SubirCertificadoPortalView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/configuracion.html'

    def post(self, request):
        form_cert = SubirCertificadoPortalForm(request.POST, request.FILES)
        if form_cert.is_valid():
            archivo = form_cert.cleaned_data['archivo_p12']
            password = form_cert.cleaned_data['password']
            try:
                meta = request.emisor.cargar_certificado_p12(archivo.read(), password)
                venc_str = meta['fecha_vencimiento'].strftime('%d/%m/%Y')
                messages.success(
                    request,
                    f"Certificado .p12 validado y cifrado correctamente. "
                    f"Titular: {meta['titular']} (Vence: {venc_str}).",
                )
                return redirect('portal:configuracion')
            except CertificadoInvalidoError as exc:
                form_cert.add_error(None, str(exc))

        messages.error(request, 'No se pudo cargar el certificado electrónico .p12.')
        return render(
            request,
            self.template_name,
            _armar_contexto_configuracion(request, form_certificado=form_cert),
        )


class GuardarEstablecimientoView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/configuracion.html'

    def post(self, request, estab_id=None):
        instancia = None
        if estab_id is not None:
            instancia = get_object_or_404(Establecimiento, pk=estab_id, emisor=request.emisor)

        form = EstablecimientoForm(
            request.POST,
            instance=instancia,
            emisor=request.emisor,
        )
        if form.is_valid():
            estab = form.save()
            accion = 'actualizado' if instancia else 'creado'
            messages.success(request, f'Establecimiento {estab.codigo} {accion} correctamente.')
            return redirect('portal:configuracion')

        messages.error(request, 'Corrige los errores al guardar el establecimiento.')
        return render(
            request,
            self.template_name,
            _armar_contexto_configuracion(request, form_establecimiento=form),
        )


class GuardarPuntoEmisionView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/configuracion.html'

    def post(self, request, punto_id=None):
        instancia = None
        if punto_id is not None:
            instancia = get_object_or_404(
                PuntoEmision,
                pk=punto_id,
                establecimiento__emisor=request.emisor,
            )

        form = PuntoEmisionForm(
            request.POST,
            instance=instancia,
            emisor=request.emisor,
        )
        if form.is_valid():
            punto = form.save()
            accion = 'actualizado' if instancia else 'creado'
            messages.success(
                request,
                f'Punto de emisión {punto.serie} {accion} (próximo secuencial: {str(punto.secuencial_siguiente).zfill(9)}).',
            )
            return redirect('portal:configuracion')

        messages.error(request, 'Corrige los errores al guardar el punto de emisión.')
        return render(
            request,
            self.template_name,
            _armar_contexto_configuracion(request, form_punto=form),
        )


class LogoEmisorView(EmisorRequiredMixin, View):
    """Sirve el logo del emisor autenticado directamente desde PostgreSQL (BinaryField)."""

    def get(self, request):
        emisor = request.emisor
        if not emisor.logo_bytes:
            raise Http404('Este emisor no tiene un logo cargado.')
        respuesta = HttpResponse(
            bytes(emisor.logo_bytes),
            content_type=emisor.logo_mime_type or 'image/png',
        )
        respuesta['Cache-Control'] = 'private, max-age=60'
        return respuesta
