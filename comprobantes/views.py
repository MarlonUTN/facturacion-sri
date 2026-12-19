from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from django.http import HttpResponse
from django.shortcuts import get_object_or_404

from .models import Comprobante
from .serializers import (
    EmitirComprobanteSerializer,
    EmitirNotaCreditoSerializer,
    ReenviarCorreoSerializer,
)
from .services.emision import (
    emitir_comprobante,
    emitir_nota_credito,
    EmisionError,
)
from .services.email_service import enviar_correo_comprobante
from .services.ride_generator import generar_ride
import logging
import traceback

logger = logging.getLogger(__name__)

class EmitirComprobanteView(APIView):
    """
    POST /api/comprobantes/emitir/
    ...
    """

    def post(self, request):
        serializer = EmitirComprobanteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        emisor = request.user

        try:
            resultado = emitir_comprobante(emisor, serializer.validated_data)
        except EmisionError as exc:
            return Response(
                {'detail': exc.mensaje, 'codigo': exc.codigo},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            tb = traceback.format_exc()
            logger.error("Error no manejado en /emitir/: %s", tb)
            return Response(
                {
                    'detail': str(exc),
                    'tipo': type(exc).__name__,
                    'traceback': tb,
                },
                status=500,
            )

        return Response(resultado, status=status.HTTP_201_CREATED)


class EmitirNotaCreditoView(APIView):
    """
    POST /api/comprobantes/notas-credito/emitir/
    POST /api/comprobantes/<comprobante_id>/nota-credito/

    Emite, firma (XAdES-BES) y autoriza en el SRI una Nota de Crédito (codDoc='04')
    para anular total o parcialmente una factura por devolución o descuento.
    """

    def post(self, request, comprobante_id=None):
        data = dict(request.data) if isinstance(request.data, dict) else request.data.copy()
        if comprobante_id is not None and not data.get('factura_id'):
            data['factura_id'] = comprobante_id

        serializer = EmitirNotaCreditoSerializer(data=data)
        serializer.is_valid(raise_exception=True)

        emisor = request.user

        try:
            resultado = emitir_nota_credito(emisor, serializer.validated_data)
        except EmisionError as exc:
            return Response(
                {'detail': exc.mensaje, 'codigo': exc.codigo},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            tb = traceback.format_exc()
            logger.error("Error no manejado en /notas-credito/emitir/: %s", tb)
            return Response(
                {
                    'detail': str(exc),
                    'tipo': type(exc).__name__,
                    'traceback': tb,
                },
                status=500,
            )

        return Response(resultado, status=status.HTTP_201_CREATED)


class DetalleComprobanteAPIView(APIView):
    """
    GET /api/comprobantes/<id>/

    Consulta el estado, montos, saldo acreditable y Notas de Crédito
    asociadas a un comprobante perteneciente al emisor autenticado.
    """

    def get(self, request, comprobante_id):
        comprobante = get_object_or_404(
            Comprobante.objects.prefetch_related('detalles', 'notas_credito'),
            id=comprobante_id,
            emisor=request.user,
        )
        data = {
            'id': comprobante.id,
            'tipo_comprobante': comprobante.tipo_comprobante,
            'numero_comprobante': comprobante.numero_comprobante,
            'secuencial': comprobante.secuencial,
            'clave_acceso': comprobante.clave_acceso,
            'referencia_externa': comprobante.referencia_externa,
            'estado': comprobante.estado,
            'numero_autorizacion': comprobante.numero_autorizacion,
            'fecha_autorizacion': (
                comprobante.fecha_autorizacion.isoformat()
                if comprobante.fecha_autorizacion
                else None
            ),
            'total_sin_impuestos': str(comprobante.total_sin_impuestos),
            'total_iva': str(comprobante.total_iva),
            'importe_total': str(comprobante.importe_total),
            'cliente': {
                'tipo_identificacion': comprobante.tipo_identificacion_comprador,
                'identificacion': comprobante.identificacion_comprador,
                'razon_social': comprobante.razon_social_comprador,
                'email': comprobante.email_comprador,
                'telefono': comprobante.telefono_comprador,
                'direccion': comprobante.direccion_comprador,
            },
            'mensaje_error': comprobante.mensaje_error,
            'creado_en': comprobante.creado_en.isoformat(),
        }
        if comprobante.es_factura:
            data.update({
                'monto_acreditado': str(comprobante.monto_acreditado),
                'saldo_disponible_nc': str(comprobante.saldo_disponible_nc),
                'puede_emitir_nota_credito': comprobante.puede_emitir_nota_credito,
                'notas_credito': [
                    {
                        'id': nc.id,
                        'numero_comprobante': nc.numero_comprobante,
                        'estado': nc.estado,
                        'importe_total': str(nc.importe_total),
                        'motivo': nc.motivo_modificacion,
                        'creado_en': nc.creado_en.isoformat(),
                    }
                    for nc in comprobante.notas_credito.all()
                ],
            })
        else:
            data.update({
                'comprobante_modificado_id': comprobante.comprobante_modificado_id,
                'cod_doc_modificado': comprobante.cod_doc_modificado,
                'num_doc_modificado': comprobante.num_doc_modificado,
                'fecha_emision_doc_sustento': (
                    comprobante.fecha_emision_doc_sustento.isoformat()
                    if comprobante.fecha_emision_doc_sustento
                    else None
                ),
                'motivo': comprobante.motivo_modificacion,
            })
        return Response(data, status=status.HTTP_200_OK)


class RideComprobanteView(APIView):
    """
    GET /api/comprobantes/<id>/ride/

    Devuelve el PDF (RIDE) de un comprobante que pertenece al emisor
    autenticado. Solo tiene sentido pedirlo una vez que esta
    AUTORIZADO (antes de eso no hay numero de autorizacion valido).
    """

    def get(self, request, comprobante_id):
        comprobante = get_object_or_404(
            Comprobante, id=comprobante_id, emisor=request.user
        )

        if comprobante.estado != Comprobante.ESTADO_AUTORIZADO:
            return Response(
                {'detail': f'El comprobante todavia no esta autorizado (estado actual: {comprobante.estado}).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        pdf_bytes = generar_ride(
            emisor=comprobante.emisor,
            comprobante=comprobante,
            detalles=comprobante.detalles.all(),
        )

        prefijo = 'nota_credito' if comprobante.es_nota_credito else 'factura'
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="{prefijo}_{comprobante.secuencial}.pdf"'
        return response


class ReenviarCorreoComprobanteView(APIView):
    """
    POST /api/comprobantes/<id>/reenviar-correo/

    Reenvia la factura electronica (RIDE en PDF + XML autorizado) al correo
    registrado en el comprobante o a un correo alternativo pasado en el body:
        {"email": "alternativo@dominio.com"}
    """

    def post(self, request, comprobante_id):
        comprobante = get_object_or_404(
            Comprobante, id=comprobante_id, emisor=request.user
        )

        if comprobante.estado != Comprobante.ESTADO_AUTORIZADO:
            return Response(
                {'detail': f'El comprobante todavia no esta autorizado (estado actual: {comprobante.estado}).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ReenviarCorreoSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email_override = serializer.validated_data.get('email')
        destinatario_efectivo = (email_override or comprobante.email_comprador or '').strip()
        if not destinatario_efectivo:
            return Response(
                {'detail': 'El comprobante no tiene un correo registrado. Indica el campo "email" en el body.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        resultado = enviar_correo_comprobante(
            comprobante=comprobante,
            destinatario_override=email_override,
            es_reenvio_manual=True,
        )

        if resultado.get('enviado'):
            return Response(
                {
                    'detail': 'Correo enviado correctamente.',
                    'destinatario': resultado['destinatario'],
                    'email_sent': comprobante.email_sent,
                    'email_sent_at': comprobante.email_sent_at.isoformat() if comprobante.email_sent_at else None,
                    'email_error': comprobante.email_error,
                },
                status=status.HTTP_200_OK,
            )

        if resultado.get('omitido'):
            return Response(
                {
                    'detail': 'No se pudo enviar el correo: direccion invalida o estado no elegible.',
                    'motivo': resultado.get('motivo', ''),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'detail': 'Fallo el envio del correo electronico.',
                'destinatario': resultado.get('destinatario', destinatario_efectivo),
                'email_sent': comprobante.email_sent,
                'email_error': comprobante.email_error,
            },
            status=status.HTTP_502_BAD_GATEWAY,
        )
