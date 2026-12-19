"""
Genera el RIDE (Representacion Impresa del Documento Electronico) en
PDF, a partir de un Comprobante ya AUTORIZADO.
"""

from decimal import Decimal
import io
import logging

from django.utils import timezone
from PIL import Image as PILImage
from reportlab.graphics.barcode import code128
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image as RLImage,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

logger = logging.getLogger(__name__)

NOMBRES_FORMAS_PAGO = {
    'efectivo': 'Sin utilización del sistema financiero (Efectivo)',
    'credito': 'Sin utilización del sistema financiero (Crédito)',
    'tarjeta_debito': 'Tarjeta de débito',
    'tarjeta_credito': 'Tarjeta de crédito',
    'transferencia': 'Otros con utilización del sistema financiero',
    '01': 'Sin utilización del sistema financiero',
    '15': 'Compensación de deudas',
    '16': 'Tarjeta de débito',
    '17': 'Dinero electrónico',
    '18': 'Tarjeta prepago',
    '19': 'Tarjeta de crédito',
    '20': 'Otros con utilización del sistema financiero',
    '21': 'Endoso de títulos',
}


def _generar_barcode(clave_acceso: str, alto_mm=15):
    """Code128 es un Flowable de reportlab -- se usa directo en el story."""
    return code128.Code128(clave_acceso, barHeight=alto_mm * mm, barWidth=0.28)


def _construir_logo_flowable(logo_bytes, max_ancho_mm=48, max_alto_mm=20):
    if not logo_bytes:
        return None
    try:
        raw = bytes(logo_bytes)
        with PILImage.open(io.BytesIO(raw)) as pil_img:
            ancho_px, alto_px = pil_img.size
        if ancho_px <= 0 or alto_px <= 0:
            return None

        max_w = max_ancho_mm * mm
        max_h = max_alto_mm * mm
        escala = min(max_w / ancho_px, max_h / alto_px)
        return RLImage(io.BytesIO(raw), width=ancho_px * escala, height=alto_px * escala)
    except Exception:
        logger.warning('No se pudo renderizar el logo del emisor en el RIDE.', exc_info=True)
        return None


def generar_ride(emisor, comprobante, detalles) -> bytes:
    """
    Devuelve los bytes del PDF del RIDE. detalles: iterable de
    DetalleComprobante (o similar) del comprobante.
    """
    detalles_lista = list(detalles)
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
    )

    styles = getSampleStyleSheet()
    estilo_normal = styles['Normal']
    estilo_normal.fontSize = 8
    estilo_negrita = ParagraphStyle('negrita', parent=estilo_normal, fontName='Helvetica-Bold')
    estilo_titulo = ParagraphStyle('titulo', parent=estilo_normal, fontName='Helvetica-Bold', fontSize=12)
    estilo_pequeno = ParagraphStyle('pequeno', parent=estilo_normal, fontSize=7)

    elementos = []

    ambiente_texto = 'PRUEBAS' if emisor.ambiente == '1' else 'PRODUCCIÓN'
    cod_estab = getattr(comprobante, 'codigo_establecimiento', '') or emisor.codigo_establecimiento
    cod_pto = getattr(comprobante, 'codigo_punto_emision', '') or emisor.codigo_punto_emision
    dir_estab = (
        getattr(comprobante, 'direccion_establecimiento', '')
        or emisor.direccion_establecimiento
        or emisor.direccion_matriz
    )
    leyenda_regimen = getattr(emisor, 'leyenda_regimen', '') or (
        'CONTRIBUYENTE RÉGIMEN RIMPE' if getattr(emisor, 'es_rimpe_emprendedor', False) else ''
    )

    info_emisor = []
    logo_flowable = _construir_logo_flowable(getattr(emisor, 'logo_bytes', None))
    if logo_flowable is not None:
        logo_flowable.hAlign = 'LEFT'
        info_emisor.append(logo_flowable)
        info_emisor.append(Spacer(1, 2 * mm))

    info_emisor.append(Paragraph(emisor.razon_social, estilo_titulo))
    if emisor.nombre_comercial:
        info_emisor.append(Paragraph(emisor.nombre_comercial, estilo_normal))
    info_emisor.append(Paragraph(f'Dirección Matriz: {emisor.direccion_matriz}', estilo_normal))
    if dir_estab:
        info_emisor.append(Paragraph(f'Dirección Sucursal: {dir_estab}', estilo_normal))
    if emisor.contribuyente_especial:
        info_emisor.append(
            Paragraph(f'Contribuyente Especial Nro: {emisor.contribuyente_especial}', estilo_normal)
        )
    info_emisor.append(
        Paragraph(
            f"Obligado a llevar contabilidad: {'SI' if emisor.obligado_contabilidad else 'NO'}",
            estilo_normal,
        )
    )
    if leyenda_regimen:
        info_emisor.append(Paragraph(leyenda_regimen, estilo_negrita))

    if comprobante.fecha_autorizacion:
        fecha_autorizacion_texto = timezone.localtime(comprobante.fecha_autorizacion).strftime('%d/%m/%Y %H:%M:%S')
    else:
        fecha_autorizacion_texto = 'No disponible'

    es_nc = getattr(comprobante, 'tipo_comprobante', '01') == '04'
    titulo_doc = 'NOTA DE CRÉDITO' if es_nc else 'FACTURA'
    numero_factura = f'{cod_estab}-{cod_pto}-{str(comprobante.secuencial).zfill(9)}'
    info_factura = [
        Paragraph(f'R.U.C.: {emisor.ruc}', estilo_negrita),
        Paragraph(titulo_doc, estilo_titulo),
        Paragraph(f'No. {numero_factura}', estilo_negrita),
        Paragraph('NÚMERO DE AUTORIZACIÓN:', estilo_pequeno),
        Paragraph(comprobante.numero_autorizacion or '(pendiente)', estilo_pequeno),
        Paragraph('FECHA Y HORA DE AUTORIZACIÓN:', estilo_pequeno),
        Paragraph(fecha_autorizacion_texto, estilo_pequeno),
        Paragraph(f'AMBIENTE: {ambiente_texto}', estilo_pequeno),
        Paragraph('EMISIÓN: NORMAL', estilo_pequeno),
    ]

    tabla_encabezado = Table(
        [[info_emisor, info_factura]],
        colWidths=[110 * mm, 70 * mm],
    )
    tabla_encabezado.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 0.5, colors.black),
        ('BOX', (1, 0), (1, 0), 0.5, colors.black),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    elementos.append(tabla_encabezado)
    elementos.append(Spacer(1, 4 * mm))

    # ---- Codigo de barras de la clave de acceso ----
    elementos.append(_generar_barcode(comprobante.clave_acceso))
    elementos.append(Paragraph(comprobante.clave_acceso, estilo_pequeno))
    elementos.append(Spacer(1, 4 * mm))

    # ---- Datos del comprador ----
    fecha_emision = timezone.localtime(comprobante.creado_en).strftime('%d/%m/%Y')
    datos_comprador = [
        [Paragraph(f'<b>Razón Social / Nombres y Apellidos:</b> {comprobante.razon_social_comprador}', estilo_normal)],
        [Paragraph(
            f'<b>Identificación:</b> {comprobante.identificacion_comprador}    '
            f'<b>Fecha Emisión:</b> {fecha_emision}',
            estilo_normal,
        )],
    ]
    if comprobante.direccion_comprador:
        datos_comprador.append([Paragraph(f'<b>Dirección:</b> {comprobante.direccion_comprador}', estilo_normal)])

    contacto_partes = []
    if getattr(comprobante, 'email_comprador', ''):
        contacto_partes.append(f'<b>Email:</b> {comprobante.email_comprador}')
    if getattr(comprobante, 'telefono_comprador', ''):
        contacto_partes.append(f'<b>Teléfono:</b> {comprobante.telefono_comprador}')
    if contacto_partes:
        datos_comprador.append([Paragraph('    '.join(contacto_partes), estilo_normal)])

    if es_nc:
        fecha_sustento = getattr(comprobante, 'fecha_emision_doc_sustento', None)
        fecha_sustento_str = fecha_sustento.strftime('%d/%m/%Y') if fecha_sustento else fecha_emision
        num_mod = getattr(comprobante, 'num_doc_modificado', '') or '—'
        motivo_mod = getattr(comprobante, 'motivo_modificacion', '') or '—'
        datos_comprador.append([
            Paragraph(
                f'<b>Comprobante que se modifica:</b> FACTURA {num_mod}    '
                f'<b>Fecha Emisión (Sustento):</b> {fecha_sustento_str}',
                estilo_normal,
            )
        ])
        datos_comprador.append([
            Paragraph(f'<b>Razón de Modificación:</b> {motivo_mod}', estilo_normal)
        ])

    tabla_comprador = Table(datos_comprador, colWidths=[180 * mm])
    tabla_comprador.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 0.5, colors.black),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    elementos.append(tabla_comprador)
    elementos.append(Spacer(1, 4 * mm))

    # ---- Detalle de items ----
    encabezados = ['Cód.', 'Descripción', 'Cant.', 'P. Unit.', 'Desc.', 'IVA', 'P. Total']
    filas = [encabezados]
    total_descuento = Decimal('0.00')
    for d in detalles_lista:
        total_descuento += Decimal(str(d.descuento))
        filas.append([
            d.codigo_principal,
            Paragraph(d.descripcion, estilo_normal),
            f'{d.cantidad:.2f}',
            f'{d.precio_unitario_sin_impuesto:.4f}',
            f'{d.descuento:.2f}',
            f'{d.tarifa_iva:.0f}%',
            f'{d.precio_total_sin_impuesto:.2f}',
        ])

    tabla_detalle = Table(
        filas,
        colWidths=[20 * mm, 65 * mm, 15 * mm, 22 * mm, 15 * mm, 13 * mm, 30 * mm],
        repeatRows=1,
    )
    tabla_detalle.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#2c3e50')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 7.5),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
        ('ALIGN', (2, 0), (-1, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    elementos.append(tabla_detalle)
    elementos.append(Spacer(1, 4 * mm))

    # ---- Totales (+ forma de pago solo para Facturas) ----
    filas_totales = [
        ['Subtotal sin impuestos:', f'{comprobante.total_sin_impuestos:.2f}'],
        ['Total descuento:', f'{total_descuento:.2f}'],
        ['IVA:', f'{comprobante.total_iva:.2f}'],
        ['VALOR TOTAL:', f'{comprobante.importe_total:.2f}'],
    ]
    tabla_totales = Table(filas_totales, colWidths=[50 * mm, 30 * mm])
    idx_total = len(filas_totales) - 1
    tabla_totales.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
        ('FONTNAME', (0, idx_total), (-1, idx_total), 'Helvetica-Bold'),
        ('BACKGROUND', (0, idx_total), (-1, idx_total), colors.HexColor('#ecf0f1')),
    ]))

    if es_nc:
        info_adicional_pie = [
            [Paragraph('<b>Información del Documento Sustento</b>', estilo_normal)],
            [Paragraph(f"Factura modificada: {getattr(comprobante, 'num_doc_modificado', '') or '—'}", estilo_pequeno)],
            [Paragraph(f"Motivo: {getattr(comprobante, 'motivo_modificacion', '') or '—'}", estilo_pequeno)],
        ]
        tabla_izq = Table(info_adicional_pie, colWidths=[83 * mm])
        tabla_izq.setStyle(TableStyle([
            ('BOX', (0, 0), (-1, -1), 0.4, colors.grey),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ]))
    else:
        pagos = comprobante.payload_original.get('pagos', [])
        filas_pago = [[Paragraph('<b>Forma de Pago</b>', estilo_normal), Paragraph('<b>Valor</b>', estilo_normal)]]
        for p in pagos:
            codigo_fp = str(p.get('forma_pago', ''))
            etiqueta_fp = NOMBRES_FORMAS_PAGO.get(codigo_fp, codigo_fp)
            filas_pago.append([Paragraph(etiqueta_fp, estilo_pequeno), f"{float(p.get('total', 0)):.2f}"])

        tabla_izq = Table(filas_pago, colWidths=[58 * mm, 25 * mm])
        tabla_izq.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
            ('FONTSIZE', (0, 0), (-1, -1), 8),
            ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ]))

    tabla_pie = Table([[tabla_izq, tabla_totales]], colWidths=[95 * mm, 85 * mm])
    tabla_pie.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    elementos.append(tabla_pie)

    doc.build(elementos)
    return buffer.getvalue()
