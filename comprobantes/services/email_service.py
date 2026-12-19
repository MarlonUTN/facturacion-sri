"""
Servicio de envio de comprobantes electronicos autorizados por correo
electronico (adjuntando RIDE en PDF y XML autorizado).

Disenado para operar en Render sin bloquear ni hacer fallar el endpoint
de emision ante demoras o caidas del proveedor de correo.
"""

from concurrent.futures import ThreadPoolExecutor
from email.utils import parseaddr
import logging
import os
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import close_old_connections, connection
from django.template.loader import render_to_string
from django.utils import timezone
from lxml import etree

from comprobantes.models import Comprobante
from comprobantes.services.ride_generator import generar_ride

logger = logging.getLogger(__name__)

# Pool ligero para envios en segundo plano dentro del proceso WSGI (Gunicorn)
_email_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='sri-email')


def es_consumidor_final(comprobante: Comprobante) -> bool:
    """True si el comprador corresponde a Consumidor Final segun reglas del SRI."""
    if comprobante.tipo_identificacion_comprador == '07':
        return True
    if (comprobante.identificacion_comprador or '').strip() == '9999999999999':
        return True
    if (comprobante.razon_social_comprador or '').strip().upper() == 'CONSUMIDOR FINAL':
        return True
    return False


def es_email_valido(email: str | None) -> bool:
    """Valida sintacticamente una direccion de correo electronico."""
    if not email or not isinstance(email, str):
        return False
    limpio = email.strip()
    if not limpio:
        return False
    try:
        validate_email(limpio)
        return True
    except ValidationError:
        return False


def normalizar_contenido_adjunto(fuente) -> bytes:
    """
    Convierte un adjunto proveniente de memoria (bytes/str/BytesIO) o
    almacenamiento/disco (Path, ruta str o FieldFile/File) a bytes.
    """
    if isinstance(fuente, (bytes, bytearray)):
        return bytes(fuente)

    if isinstance(fuente, Path):
        return fuente.read_bytes()

    if hasattr(fuente, 'read'):
        pos = fuente.tell() if hasattr(fuente, 'tell') else None
        contenido = fuente.read()
        if pos is not None and hasattr(fuente, 'seek'):
            fuente.seek(pos)
        if isinstance(contenido, str):
            return contenido.encode('utf-8')
        return bytes(contenido)

    if isinstance(fuente, str):
        if '\n' not in fuente and '<' not in fuente and len(fuente) < 500 and os.path.isfile(fuente):
            return Path(fuente).read_bytes()
        return fuente.encode('utf-8')

    raise TypeError(f'Tipo de adjunto no soportado: {type(fuente).__name__}')


def construir_xml_autorizado_sri(comprobante: Comprobante) -> bytes:
    """
    Construye el XML autorizado listo para entregar al cliente. Si
    comprobante.xml_firmado aun no viene envuelto en el nodo <autorizacion>
    oficial del SRI, lo envuelve incluyendo estado, numeroAutorizacion,
    fechaAutorizacion, ambiente y CDATA del comprobante firmado.
    """
    xml_interno = (comprobante.xml_firmado or comprobante.xml_generado or '').strip()
    if not xml_interno:
        raise ValueError('El comprobante no contiene XML generado/firmado.')

    if '<autorizacion' in xml_interno:
        return xml_interno.encode('utf-8')

    emisor = comprobante.emisor
    ambiente_texto = 'PRUEBAS' if emisor.ambiente == '1' else 'PRODUCCIÓN'
    if comprobante.fecha_autorizacion:
        fecha_aut = timezone.localtime(comprobante.fecha_autorizacion).strftime('%d/%m/%Y %H:%M:%S')
    else:
        fecha_aut = timezone.localtime(comprobante.creado_en).strftime('%d/%m/%Y %H:%M:%S')

    raiz = etree.Element('autorizacion')
    etree.SubElement(raiz, 'estado').text = comprobante.estado
    etree.SubElement(raiz, 'numeroAutorizacion').text = (
        comprobante.numero_autorizacion or comprobante.clave_acceso
    )
    etree.SubElement(raiz, 'fechaAutorizacion').text = fecha_aut
    etree.SubElement(raiz, 'ambiente').text = ambiente_texto
    nodo_comp = etree.SubElement(raiz, 'comprobante')
    nodo_comp.text = etree.CDATA(xml_interno)

    return etree.tostring(raiz, xml_declaration=True, encoding='UTF-8')


def obtener_numero_factura(comprobante: Comprobante) -> str:
    emisor = comprobante.emisor
    cod_estab = getattr(comprobante, 'codigo_establecimiento', '') or emisor.codigo_establecimiento
    cod_pto = getattr(comprobante, 'codigo_punto_emision', '') or emisor.codigo_punto_emision
    secuencial = str(comprobante.secuencial).zfill(9)
    return f'{cod_estab}-{cod_pto}-{secuencial}'


def obtener_remitente_por_emisor(emisor) -> tuple[str, list[str]]:
    """
    Construye el header `From` usando el Nombre Comercial (o Razon Social) del
    Emisor junto al correo tecnico autenticado en el servidor, y configura
    `Reply-To` hacia el correo de contacto del Emisor si esta definido.
    """
    nombre_emisor = (emisor.nombre_comercial or emisor.razon_social or 'Facturación Electrónica').strip()
    nombre_limpio = nombre_emisor.replace('"', '').replace('\r', ' ').replace('\n', ' ').strip()
    _, correo_tecnico = parseaddr(settings.DEFAULT_FROM_EMAIL)
    if correo_tecnico and '@' in correo_tecnico:
        from_header = f'"{nombre_limpio} - Facturación Electrónica" <{correo_tecnico}>'
    else:
        from_header = settings.DEFAULT_FROM_EMAIL

    reply_to = []
    email_contacto = (getattr(emisor, 'email_contacto', '') or '').strip()
    if es_email_valido(email_contacto):
        reply_to.append(email_contacto)

    return from_header, reply_to


def construir_mensaje_factura(
    comprobante: Comprobante,
    destinatario: str,
    pdf_source=None,
    xml_source=None,
) -> EmailMultiAlternatives:
    """
    Arma el objeto EmailMultiAlternatives con cuerpo texto plano,
    alternativa HTML y adjuntos PDF (RIDE) y XML autorizado.
    """
    emisor = comprobante.emisor
    numero_factura = obtener_numero_factura(comprobante)
    nombre_emisor = emisor.nombre_comercial or emisor.razon_social
    ambiente_texto = 'PRUEBAS' if emisor.ambiente == '1' else 'PRODUCCIÓN'

    fecha_emision = timezone.localtime(comprobante.creado_en).strftime('%d/%m/%Y')
    if comprobante.fecha_autorizacion:
        fecha_autorizacion = timezone.localtime(comprobante.fecha_autorizacion).strftime('%d/%m/%Y %H:%M:%S')
    else:
        fecha_autorizacion = 'No disponible'

    nombre_pdf = f'RIDE_{numero_factura}.pdf'
    nombre_xml = f'XML_{numero_factura}.xml'
    es_nc = getattr(comprobante, 'tipo_comprobante', '01') == '04'
    tipo_doc_titulo = 'NOTA DE CRÉDITO' if es_nc else 'FACTURA'
    tipo_doc_etiqueta = 'Nota de Crédito' if es_nc else 'Factura'
    tipo_doc_texto = 'nota de crédito electrónica' if es_nc else 'factura electrónica'

    contexto = {
        'emisor': emisor,
        'comprobante': comprobante,
        'es_nota_credito': es_nc,
        'tipo_doc_titulo': tipo_doc_titulo,
        'tipo_doc_etiqueta': tipo_doc_etiqueta,
        'tipo_doc_texto': tipo_doc_texto,
        'nombre_emisor': nombre_emisor,
        'numero_factura': numero_factura,
        'fecha_emision': fecha_emision,
        'fecha_autorizacion': fecha_autorizacion,
        'ambiente_texto': ambiente_texto,
        'numero_autorizacion': comprobante.numero_autorizacion or comprobante.clave_acceso,
        'importe_total': f'{comprobante.importe_total:.2f}',
        'nombre_pdf': nombre_pdf,
        'nombre_xml': nombre_xml,
    }

    cuerpo_texto = render_to_string('comprobantes/email/factura_autorizada.txt', contexto)
    cuerpo_html = render_to_string('comprobantes/email/factura_autorizada.html', contexto)

    if es_nc:
        asunto = f'Nota de Crédito Electrónica No. {numero_factura} - {nombre_emisor}'
    else:
        asunto = f'Factura Electrónica No. {numero_factura} - {nombre_emisor}'

    if pdf_source is None:
        detalles = list(comprobante.detalles.all())
        pdf_bytes = generar_ride(emisor=emisor, comprobante=comprobante, detalles=detalles)
    else:
        pdf_bytes = normalizar_contenido_adjunto(pdf_source)

    if xml_source is None:
        xml_bytes = construir_xml_autorizado_sri(comprobante)
    else:
        xml_bytes = normalizar_contenido_adjunto(xml_source)

    from_email, reply_to = obtener_remitente_por_emisor(emisor)

    mensaje = EmailMultiAlternatives(
        subject=asunto,
        body=cuerpo_texto,
        from_email=from_email,
        to=[destinatario.strip()],
        reply_to=reply_to or None,
    )
    mensaje.attach_alternative(cuerpo_html, 'text/html')
    mensaje.attach(nombre_pdf, pdf_bytes, 'application/pdf')
    mensaje.attach(nombre_xml, xml_bytes, 'application/xml')
    return mensaje


def enviar_correo_comprobante(
    comprobante: Comprobante,
    destinatario_override: str | None = None,
    es_reenvio_manual: bool = False,
    pdf_source=None,
    xml_source=None,
) -> dict:
    """
    Ejecuta el envio del correo para un comprobante AUTORIZADO y persiste
    el estado de trazabilidad (email_sent, email_sent_at, email_error).
    """
    if comprobante.estado != Comprobante.ESTADO_AUTORIZADO:
        return {
            'enviado': False,
            'omitido': True,
            'motivo': f'Comprobante no autorizado (estado={comprobante.estado}).',
        }

    if not es_reenvio_manual and es_consumidor_final(comprobante):
        logger.info(
            'Envio de correo omitido para comprobante %s: cliente es Consumidor Final.',
            comprobante.id,
        )
        return {
            'enviado': False,
            'omitido': True,
            'motivo': 'consumidor_final',
        }

    destinatario = (destinatario_override or comprobante.email_comprador or '').strip()
    if not es_email_valido(destinatario):
        logger.info(
            'Envio de correo omitido para comprobante %s: correo ausente o invalido (%r).',
            comprobante.id,
            destinatario,
        )
        return {
            'enviado': False,
            'omitido': True,
            'motivo': 'sin_email_valido',
        }

    try:
        mensaje = construir_mensaje_factura(
            comprobante=comprobante,
            destinatario=destinatario,
            pdf_source=pdf_source,
            xml_source=xml_source,
        )
        mensaje.send(fail_silently=False)
    except Exception as exc:
        detalle_error = f'{type(exc).__name__}: {exc}'
        logger.exception(
            'Error al enviar correo del comprobante %s a %s',
            comprobante.id,
            destinatario,
        )
        comprobante.email_sent = False
        comprobante.email_error = detalle_error
        comprobante.save(update_fields=['email_sent', 'email_error', 'actualizado_en'])
        return {
            'enviado': False,
            'omitido': False,
            'destinatario': destinatario,
            'error': detalle_error,
        }

    ahora = timezone.now()
    campos_actualizar = ['email_sent', 'email_sent_at', 'email_error', 'actualizado_en']
    comprobante.email_sent = True
    comprobante.email_sent_at = ahora
    comprobante.email_error = ''

    if (
        es_reenvio_manual
        and destinatario_override
        and not comprobante.email_comprador
        and not es_consumidor_final(comprobante)
    ):
        comprobante.email_comprador = destinatario
        campos_actualizar.append('email_comprador')

    comprobante.save(update_fields=campos_actualizar)
    logger.info(
        'Correo de factura %s enviado exitosamente a %s.',
        obtener_numero_factura(comprobante),
        destinatario,
    )
    return {
        'enviado': True,
        'omitido': False,
        'destinatario': destinatario,
        'email_sent_at': ahora,
    }


def _tarea_envio_background(comprobante_id: int) -> None:
    """Worker ejecutado en hilo secundario: limpia conexiones DB al iniciar y cerrar."""
    close_old_connections()
    try:
        comprobante = (
            Comprobante.objects.select_related('emisor')
            .prefetch_related('detalles')
            .get(pk=comprobante_id)
        )
        enviar_correo_comprobante(comprobante, es_reenvio_manual=False)
    except Exception:
        logger.exception(
            'Error inesperado en tarea background de correo para comprobante_id=%s',
            comprobante_id,
        )
    finally:
        connection.close()


def encolar_envio_correo_factura(comprobante: Comprobante) -> None:
    """
    Dispara el envio automatico tras autorizar en el SRI sin bloquear
    la respuesta HTTP.
    """
    try:
        if comprobante.estado != Comprobante.ESTADO_AUTORIZADO:
            return
        if comprobante.email_sent:
            return
        if es_consumidor_final(comprobante) or not es_email_valido(comprobante.email_comprador):
            return

        if getattr(settings, 'EMAIL_ASYNC_ENABLED', True):
            _email_executor.submit(_tarea_envio_background, comprobante.id)
        else:
            enviar_correo_comprobante(comprobante, es_reenvio_manual=False)
    except Exception:
        logger.exception(
            'No se pudo encolar el envio de correo para comprobante %s',
            getattr(comprobante, 'id', None),
        )
