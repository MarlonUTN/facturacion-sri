from decimal import Decimal, InvalidOperation
import json

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.forms import ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views import View
from django.views.generic import DetailView, ListView

from comprobantes.models import Comprobante
from comprobantes.services.calculos import calcular_linea, calcular_totales
from comprobantes.services.email_service import (
    construir_xml_autorizado_sri,
    enviar_correo_comprobante,
    obtener_numero_factura,
)
from comprobantes.services.emision import (
    EmisionError,
    emitir_comprobante,
    reintentar_comprobante,
)
from comprobantes.services.ride_generator import generar_ride
from emisores.models import PuntoEmision

from .forms_catalogos import validar_identificacion_sri
from .mixins import EmisorRequiredMixin
from .models import Cliente, Producto

FORMAS_PAGO_PORTAL = [
    ('20', 'Otros con utilización del sistema financiero (Transferencia / Depósito)'),
    ('01', 'Sin utilización del sistema financiero (Efectivo)'),
    ('19', 'Tarjeta de Crédito'),
    ('16', 'Tarjeta de Débito'),
    ('15', 'Compensación de deudas'),
]


class NuevaFacturaManualView(EmisorRequiredMixin, View):
    template_name = 'portal/facturador/nueva_factura.html'

    def _obtener_puntos_activos(self, emisor):
        emisor.obtener_o_crear_punto_emision_principal()
        return list(
            PuntoEmision.objects.select_related('establecimiento')
            .filter(
                establecimiento__emisor=emisor,
                establecimiento__activo=True,
                activo=True,
            )
            .order_by('-es_principal', 'establecimiento__codigo', 'codigo')
        )

    def _contexto(self, request, *, estado_inicial=None, errores=None):
        emisor = request.emisor
        pendientes = emisor.requisitos_pendientes_emision()
        puntos = self._obtener_puntos_activos(emisor)
        punto_principal = puntos[0] if puntos else None

        clientes_catalogo = list(
            Cliente.objects.filter(emisor=emisor, activo=True)
            .order_by('razon_social')
            .values(
                'id',
                'tipo_identificacion',
                'identificacion',
                'razon_social',
                'email',
                'direccion',
                'telefono',
            )
        )
        productos_catalogo = [
            {
                'id': p.id,
                'codigo': p.codigo,
                'descripcion': p.descripcion,
                'precio_unitario': str(p.precio_unitario.quantize(Decimal('0.0001'))),
                'codigo_porcentaje_iva': p.codigo_porcentaje_iva,
            }
            for p in Producto.objects.filter(emisor=emisor, activo=True).order_by('descripcion')
        ]

        tarifa_default = (
            Producto.IVA_0
            if emisor.regimen == emisor.REGIMEN_RIMPE_NEGOCIO_POPULAR
            else Producto.IVA_15
        )

        return {
            'area_activa': 'portal',
            'nav_seccion': 'nueva_factura',
            'emisor': emisor,
            'emisor_propio': emisor,
            'bloqueado_onboarding': len(pendientes) > 0,
            'pendientes_onboarding': pendientes,
            'puntos_emision': puntos,
            'punto_principal': punto_principal,
            'formas_pago': FORMAS_PAGO_PORTAL,
            'clientes_catalogo': clientes_catalogo,
            'productos_catalogo': productos_catalogo,
            'tarifa_iva_default': tarifa_default,
            'estado_inicial': estado_inicial,
            'errores_emision': errores or [],
        }

    def get(self, request):
        return render(request, self.template_name, self._contexto(request))

    def post(self, request):
        emisor = request.emisor
        pendientes = emisor.requisitos_pendientes_emision()
        if pendientes:
            return render(
                request,
                self.template_name,
                self._contexto(request, errores=pendientes),
            )

        errores = []
        punto_id = request.POST.get('punto_emision_id')
        es_cf = request.POST.get('es_consumidor_final') == '1'
        tipo_id = (request.POST.get('tipo_identificacion') or '04').strip()
        identificacion = (request.POST.get('identificacion') or '').strip()
        razon_social = (request.POST.get('razon_social') or '').strip()
        email = (request.POST.get('email') or '').strip()
        direccion = (request.POST.get('direccion') or '').strip()
        telefono = (request.POST.get('telefono') or '').strip()
        guardar_cliente = request.POST.get('guardar_en_catalogo') == 'on'

        forma_pago = (request.POST.get('forma_pago') or '20').strip()
        plazo_raw = (request.POST.get('plazo') or '').strip()
        unidad_tiempo = (request.POST.get('unidad_tiempo') or 'dias').strip()
        items_raw = request.POST.get('items_json') or '[]'

        try:
            items_lista = json.loads(items_raw)
            if not isinstance(items_lista, list):
                items_lista = []
        except ValueError:
            items_lista = []
            errores.append('El formato de los ítems enviados no es válido.')

        estado_inicial = {
            'punto_emision_id': punto_id,
            'es_consumidor_final': es_cf,
            'tipo_identificacion': tipo_id,
            'identificacion': identificacion,
            'razon_social': razon_social,
            'email': email,
            'direccion': direccion,
            'telefono': telefono,
            'guardar_en_catalogo': guardar_cliente,
            'forma_pago': forma_pago,
            'plazo': plazo_raw,
            'unidad_tiempo': unidad_tiempo,
            'items': items_lista,
        }

        punto = (
            PuntoEmision.objects.select_related('establecimiento')
            .filter(
                pk=punto_id,
                establecimiento__emisor=emisor,
                establecimiento__activo=True,
                activo=True,
            )
            .first()
        )
        if punto is None:
            punto = emisor.obtener_o_crear_punto_emision_principal()

        # 1. Validacion de comprador
        if es_cf:
            cliente_payload = {
                'tipo_identificacion': '07',
                'identificacion': '9999999999999',
                'razon_social': 'CONSUMIDOR FINAL',
                'direccion': '',
                'email': '',
                'telefono': '',
            }
        else:
            try:
                identificacion = validar_identificacion_sri(tipo_id, identificacion)
            except ValidationError as exc:
                errores.extend(exc.messages)

            if not razon_social:
                errores.append('Ingresa la Razón Social o nombres del cliente.')

            cliente_payload = {
                'tipo_identificacion': tipo_id,
                'identificacion': identificacion,
                'razon_social': razon_social,
                'direccion': direccion,
                'email': email,
                'telefono': telefono,
            }

        # 2. Validacion y pre-calculo de lineas
        if not items_lista:
            errores.append('Agrega al menos un producto o servicio a la factura.')

        items_payload = []
        lineas_calculadas = []
        for idx, item in enumerate(items_lista, start=1):
            codigo = str(item.get('codigo') or '').strip()[:25]
            descripcion = str(item.get('descripcion') or '').strip()[:300]
            cod_iva = str(item.get('codigo_porcentaje_iva') or '4').strip()

            if not codigo:
                codigo = f'ITEM-{idx:02d}'
            if not descripcion:
                errores.append(f'La línea #{idx} requiere una descripción.')
                continue

            try:
                cantidad = Decimal(str(item.get('cantidad', '0')))
                precio_unit = Decimal(str(item.get('precio_unitario_sin_impuesto', '0')))
                descuento = Decimal(str(item.get('descuento') or '0'))
            except (InvalidOperation, TypeError, ValueError):
                errores.append(f'Los valores numéricos de la línea #{idx} son inválidos.')
                continue

            if cantidad <= Decimal('0'):
                errores.append(f'La cantidad en la línea #{idx} debe ser mayor a 0.')
                continue
            if precio_unit <= Decimal('0'):
                errores.append(f'El precio unitario en la línea #{idx} debe ser mayor a 0.')
                continue
            if descuento < Decimal('0') or descuento >= (cantidad * precio_unit):
                errores.append(
                    f'El descuento en la línea #{idx} debe ser mayor o igual a 0 y menor al subtotal de la línea.'
                )
                continue

            try:
                calc = calcular_linea(
                    precio_unitario_sin_impuesto=precio_unit,
                    cantidad=cantidad,
                    descuento=descuento,
                    codigo_porcentaje_iva=cod_iva,
                )
            except ValueError as exc:
                errores.append(f'Línea #{idx}: {exc}')
                continue

            lineas_calculadas.append(calc)
            items_payload.append({
                'codigo': codigo,
                'descripcion': descripcion,
                'cantidad': cantidad,
                'precio_unitario_sin_impuesto': precio_unit,
                'descuento': descuento,
                'codigo_porcentaje_iva': cod_iva,
            })

        totales = calcular_totales(lineas_calculadas) if lineas_calculadas else None

        # Regla SRI Ecuador: Consumidor Final maximo $50.00
        if es_cf and totales and totales['importe_total'] > Decimal('50.00'):
            errores.append(
                f"El total de la factura (${totales['importe_total']:.2f}) supera los $50.00. "
                'Por normativa del SRI, las ventas mayores a $50.00 requieren identificar al comprador con Cédula, RUC o Pasaporte.'
            )

        plazo_int = None
        if plazo_raw:
            if not plazo_raw.isdigit() or int(plazo_raw) <= 0:
                errores.append('El plazo de crédito debe ser un número entero positivo.')
            else:
                plazo_int = int(plazo_raw)

        if errores:
            return render(
                request,
                self.template_name,
                self._contexto(request, estado_inicial=estado_inicial, errores=errores),
            )

        # Guardar/actualizar cliente en el catalogo del emisor si lo solicito
        if guardar_cliente and not es_cf:
            Cliente.objects.update_or_create(
                emisor=emisor,
                identificacion=identificacion,
                defaults={
                    'tipo_identificacion': tipo_id,
                    'razon_social': razon_social,
                    'email': email,
                    'direccion': direccion,
                    'telefono': telefono,
                    'activo': True,
                },
            )

        pago_dict = {
            'forma_pago': forma_pago,
            'total': totales['importe_total'],
        }
        if plazo_int:
            pago_dict['plazo'] = plazo_int
            pago_dict['unidad_tiempo'] = unidad_tiempo if unidad_tiempo in ('dias', 'meses') else 'dias'

        payload_emision = {
            'cliente': cliente_payload,
            'items': items_payload,
            'pagos': [pago_dict],
        }

        try:
            resultado = emitir_comprobante(emisor, payload_emision, punto_emision=punto)
        except EmisionError as exc:
            return render(
                request,
                self.template_name,
                self._contexto(request, estado_inicial=estado_inicial, errores=[exc.mensaje]),
            )

        comp_id = resultado['id']
        if resultado['estado'] == Comprobante.ESTADO_AUTORIZADO:
            messages.success(
                request,
                f"¡Factura {punto.serie}-{resultado['secuencial']} AUTORIZADA exitosamente por el SRI!",
            )
        else:
            messages.error(
                request,
                f"El comprobante se registró con estado {resultado['estado']}. "
                'Revisa el detalle del mensaje del SRI abajo.',
            )
        return redirect('portal:comprobante_detalle', comprobante_id=comp_id)


class ComprobanteListView(EmisorRequiredMixin, ListView):
    model = Comprobante
    template_name = 'portal/facturador/comprobantes_lista.html'
    context_object_name = 'comprobantes'
    paginate_by = 20

    def get_queryset(self):
        qs = Comprobante.objects.filter(emisor=self.request.emisor).order_by('-creado_en')

        q = (self.request.GET.get('q') or '').strip()
        estado = (self.request.GET.get('estado') or '').strip()
        fecha_desde = parse_date((self.request.GET.get('fecha_desde') or '').strip())
        fecha_hasta = parse_date((self.request.GET.get('fecha_hasta') or '').strip())

        if q:
            qs = qs.filter(
                Q(razon_social_comprador__icontains=q)
                | Q(identificacion_comprador__icontains=q)
                | Q(secuencial__icontains=q)
                | Q(clave_acceso__icontains=q)
            )
        if estado:
            qs = qs.filter(estado=estado)
        if fecha_desde:
            qs = qs.filter(creado_en__date__gte=fecha_desde)
        if fecha_hasta:
            qs = qs.filter(creado_en__date__lte=fecha_hasta)

        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        qs_filtrado = self.object_list
        resumen = qs_filtrado.aggregate(
            total_filtrados=Count('id'),
            autorizados=Count('id', filter=Q(estado=Comprobante.ESTADO_AUTORIZADO)),
            suma_autorizados=Sum(
                'importe_total',
                filter=Q(estado=Comprobante.ESTADO_AUTORIZADO),
            ),
        )
        ctx.update({
            'nav_seccion': 'comprobantes',
            'estados_choices': Comprobante.ESTADO_CHOICES,
            'filtros': {
                'q': self.request.GET.get('q', ''),
                'estado': self.request.GET.get('estado', ''),
                'fecha_desde': self.request.GET.get('fecha_desde', ''),
                'fecha_hasta': self.request.GET.get('fecha_hasta', ''),
            },
            'resumen_filtro': {
                'total': resumen['total_filtrados'] or 0,
                'autorizados': resumen['autorizados'] or 0,
                'suma_autorizados': resumen['suma_autorizados'] or Decimal('0.00'),
            },
        })
        return ctx


class ComprobanteDetalleView(EmisorRequiredMixin, DetailView):
    model = Comprobante
    template_name = 'portal/facturador/comprobante_detalle.html'
    context_object_name = 'comprobante'
    pk_url_kwarg = 'comprobante_id'

    def get_queryset(self):
        return Comprobante.objects.filter(
            emisor=self.request.emisor
        ).prefetch_related('detalles')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['nav_seccion'] = 'comprobantes'
        ctx['detalles'] = list(self.object.detalles.all())
        ctx['total_descuento'] = sum(
            (d.descuento for d in ctx['detalles']), Decimal('0.00')
        )
        return ctx


class DescargarRidePortalView(EmisorRequiredMixin, View):
    def get(self, request, comprobante_id):
        comprobante = get_object_or_404(
            Comprobante.objects.prefetch_related('detalles'),
            pk=comprobante_id,
            emisor=request.emisor,
        )
        if comprobante.estado != Comprobante.ESTADO_AUTORIZADO:
            messages.error(
                request,
                f'El RIDE solo está disponible para comprobantes AUTORIZADOS (estado actual: {comprobante.estado}).',
            )
            return redirect('portal:comprobante_detalle', comprobante_id=comprobante.id)

        pdf_bytes = generar_ride(
            emisor=request.emisor,
            comprobante=comprobante,
            detalles=comprobante.detalles.all(),
        )
        numero = obtener_numero_factura(comprobante)
        modo = 'attachment' if request.GET.get('dl') == '1' else 'inline'
        respuesta = HttpResponse(pdf_bytes, content_type='application/pdf')
        respuesta['Content-Disposition'] = f'{modo}; filename="RIDE_{numero}.pdf"'
        return respuesta


class DescargarXmlPortalView(EmisorRequiredMixin, View):
    def get(self, request, comprobante_id):
        comprobante = get_object_or_404(
            Comprobante,
            pk=comprobante_id,
            emisor=request.emisor,
        )
        if comprobante.estado == Comprobante.ESTADO_AUTORIZADO:
            xml_bytes = construir_xml_autorizado_sri(comprobante)
        else:
            contenido = (comprobante.xml_firmado or comprobante.xml_generado or '').strip()
            if not contenido:
                raise Http404('Este comprobante no tiene XML generado.')
            xml_bytes = contenido.encode('utf-8')

        numero = obtener_numero_factura(comprobante)
        respuesta = HttpResponse(xml_bytes, content_type='application/xml; charset=utf-8')
        respuesta['Content-Disposition'] = f'attachment; filename="XML_{numero}.xml"'
        return respuesta


class ReenviarCorreoPortalView(EmisorRequiredMixin, View):
    def post(self, request, comprobante_id):
        comprobante = get_object_or_404(
            Comprobante,
            pk=comprobante_id,
            emisor=request.emisor,
        )
        email_destino = (request.POST.get('email') or comprobante.email_comprador or '').strip()
        if not email_destino:
            messages.error(request, 'Indica una dirección de correo electrónico válida para enviar el comprobante.')
            return redirect('portal:comprobante_detalle', comprobante_id=comprobante.id)

        resultado = enviar_correo_comprobante(
            comprobante=comprobante,
            destinatario_override=email_destino,
            es_reenvio_manual=True,
        )
        if resultado.get('enviado'):
            messages.success(
                request,
                f"Factura {comprobante.numero_comprobante} enviada correctamente a {resultado['destinatario']}.",
            )
        else:
            motivo = resultado.get('error') or resultado.get('motivo') or 'Error desconocido'
            messages.error(request, f'No se pudo enviar el correo: {motivo}')

        siguiente = request.POST.get('next')
        if siguiente == 'lista':
            return redirect('portal:comprobantes_lista')
        return redirect('portal:comprobante_detalle', comprobante_id=comprobante.id)


class ReintentarSriPortalView(EmisorRequiredMixin, View):
    def post(self, request, comprobante_id):
        comprobante = get_object_or_404(
            Comprobante,
            pk=comprobante_id,
            emisor=request.emisor,
        )
        try:
            resultado = reintentar_comprobante(comprobante)
            if resultado['estado'] == Comprobante.ESTADO_AUTORIZADO:
                messages.success(
                    request,
                    f'¡Comprobante {comprobante.numero_comprobante} AUTORIZADO exitosamente por el SRI!',
                )
            else:
                messages.error(
                    request,
                    f"El SRI respondió con estado {resultado['estado']}. Revisa el mensaje detallado.",
                )
        except EmisionError as exc:
            messages.error(request, exc.mensaje)

        return redirect('portal:comprobante_detalle', comprobante_id=comprobante.id)
