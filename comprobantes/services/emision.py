from datetime import date
from decimal import Decimal
from django.db import transaction, IntegrityError

from comprobantes.models import Comprobante, DetalleComprobante
from comprobantes.services.calculos import calcular_linea, calcular_totales
from comprobantes.services.clave_acceso import generar_clave_acceso
from comprobantes.services.xml_builder import construir_xml_factura
from comprobantes.services.firmador_xades import firmar_xades_bes
from comprobantes.services.sri_client import procesar_comprobante_completo
from core.crypto import descifrar_bytes, descifrar_texto

# Catalogo de formas de pago del SRI (acepta tanto slugs legibles del POS
# como codigos oficiales de 2 digitos del SRI usados por el Portal Web).
FORMAS_PAGO_SRI = {
    'efectivo': '01',
    'tarjeta_debito': '16',
    'tarjeta_credito': '19',
    'transferencia': '20',
    'credito': '01',
    '01': '01',  # Sin utilizacion del sistema financiero
    '15': '15',  # Compensacion de deudas
    '16': '16',  # Tarjeta de debito
    '17': '17',  # Dinero electronico
    '18': '18',  # Tarjeta prepago
    '19': '19',  # Tarjeta de credito
    '20': '20',  # Otros con utilizacion del sistema financiero
    '21': '21',  # Endoso de titulos
}


class EmisionError(Exception):
    """Error de validacion de negocio (no de infraestructura)."""
    def __init__(self, mensaje, codigo='error_emision'):
        self.mensaje = mensaje
        self.codigo = codigo
        super().__init__(mensaje)


def _validar_emisor_habilitado(emisor):
    if not emisor.activo:
        raise EmisionError(
            'La cuenta de este emisor se encuentra suspendida.',
            codigo='emisor_suspendido',
        )

    if not emisor.certificado_p12:
        raise EmisionError(
            'Este emisor todavia no tiene un certificado .p12 cargado.',
            codigo='sin_certificado',
        )

    if getattr(emisor, 'estado_certificado', None) == emisor.CERT_VENCIDO:
        raise EmisionError(
            'El certificado de firma electrónica (.p12) ha expirado. Sube uno vigente.',
            codigo='certificado_vencido',
        )

    if not (emisor.razon_social or '').strip() or not (emisor.direccion_matriz or '').strip():
        raise EmisionError(
            'La configuración fiscal del emisor está incompleta (Razón Social o Dirección Matriz).',
            codigo='configuracion_incompleta',
        )


def emitir_comprobante(emisor, payload: dict, punto_emision=None) -> dict:
    """
    Punto de entrada unico para emitir una factura (desde API POS o Portal Web).
    Devuelve un dict con el resultado, 100% compatible con el contrato del POS.
    """
    if not emisor.activo:
        raise EmisionError(
            'La cuenta de este emisor se encuentra suspendida.',
            codigo='emisor_suspendido',
        )

    referencia_externa = payload.get('referencia_externa', '')

    # --- Idempotencia real: solo se "cortocircuita" si YA esta AUTORIZADO ---
    if referencia_externa:
        existente = Comprobante.objects.filter(
            emisor=emisor, referencia_externa=referencia_externa
        ).first()
        if existente:
            if existente.estado == Comprobante.ESTADO_AUTORIZADO:
                return _serializar_resultado(existente)
            return _reintentar_existente(existente)

    _validar_emisor_habilitado(emisor)

    if punto_emision is not None:
        if (
            punto_emision.establecimiento.emisor_id != emisor.id
            or not punto_emision.activo
            or not punto_emision.establecimiento.activo
        ):
            raise EmisionError(
                'El punto de emisión seleccionado no pertenece al emisor o está inactivo.',
                codigo='punto_emision_invalido',
            )
    else:
        punto_emision = emisor.obtener_o_crear_punto_emision_principal()

    items = payload.get('items') or []
    if not items:
        raise EmisionError('El comprobante debe tener al menos un item.', codigo='sin_items')

    pagos_payload = payload.get('pagos') or []
    if not pagos_payload:
        raise EmisionError('Debe indicar al menos una forma de pago.', codigo='sin_pagos')

    # --- 1. Calcular cada linea ---
    lineas_calculadas = []
    for item in items:
        try:
            calculo = calcular_linea(
                precio_unitario_sin_impuesto=item['precio_unitario_sin_impuesto'],
                cantidad=item['cantidad'],
                tiene_iva=item.get('tiene_iva'),
                descuento=item.get('descuento', 0),
                codigo_porcentaje_iva=item.get('codigo_porcentaje_iva'),
            )
        except KeyError as exc:
            raise EmisionError(f'Falta el campo {exc} en un item.', codigo='item_invalido')
        except ValueError as exc:
            raise EmisionError(str(exc), codigo='item_invalido')
        calculo['_original'] = item
        lineas_calculadas.append(calculo)

    totales = calcular_totales(lineas_calculadas)

    # --- 2. Formas de pago: traducir a codigos del SRI ---
    formas_pago_sri = []
    for pago in pagos_payload:
        clave_fp = str(pago.get('forma_pago', '')).strip()
        codigo = FORMAS_PAGO_SRI.get(clave_fp)
        if not codigo:
            raise EmisionError(
                f"Forma de pago '{pago.get('forma_pago')}' no reconocida.",
                codigo='forma_pago_invalida',
            )
        fp = {'codigo': codigo, 'total': Decimal(str(pago['total']))}
        if pago.get('plazo'):
            fp['plazo'] = pago['plazo']
            fp['unidad_tiempo'] = pago.get('unidad_tiempo', 'dias')
        formas_pago_sri.append(fp)

    # Tolerancia de redondeo de 1-2 centavos entre POS y redondeo por linea SRI
    suma_pagos = sum((p['total'] for p in formas_pago_sri), Decimal('0'))
    diferencia = totales['importe_total'] - suma_pagos
    if abs(diferencia) > Decimal('0.02'):
        raise EmisionError(
            f"La suma de los pagos ({suma_pagos}) no coincide con el total de la venta ({totales['importe_total']}).",
            codigo='pagos_no_cuadran',
        )
    if diferencia != 0:
        formas_pago_sri[-1]['total'] = formas_pago_sri[-1]['total'] + diferencia

    payload_guardar = dict(payload)
    payload_guardar['pagos'] = [
        {**dict(orig), 'total': fp['total']}
        for orig, fp in zip(pagos_payload, formas_pago_sri)
    ]

    # --- 3. Datos del comprador (opcional -> consumidor final) ---
    cliente = payload.get('cliente') or {}
    tipo_id = cliente.get('tipo_identificacion', '07')
    identificacion = cliente.get('identificacion', '9999999999999')
    razon_social = cliente.get('razon_social', 'CONSUMIDOR FINAL')
    direccion = cliente.get('direccion', '') or ''
    email_comprador = (cliente.get('email') or '').strip()
    telefono_comprador = (cliente.get('telefono') or '').strip()

    cod_estab = punto_emision.establecimiento.codigo
    cod_pto = punto_emision.codigo
    dir_estab = (
        punto_emision.establecimiento.direccion
        or emisor.direccion_establecimiento
        or emisor.direccion_matriz
    )

    # --- 4. Secuencial + clave de acceso (transaccion atomica con lock en PuntoEmision) ---
    with transaction.atomic():
        secuencial = punto_emision.tomar_siguiente_secuencial()
        if punto_emision.es_principal:
            emisor.secuencial_factura = secuencial

        clave_acceso = generar_clave_acceso(
            fecha_emision=date.today(),
            ruc=emisor.ruc,
            ambiente=emisor.ambiente,
            codigo_establecimiento=cod_estab,
            codigo_punto_emision=cod_pto,
            secuencial=secuencial,
        )

        try:
            comprobante = Comprobante.objects.create(
                emisor=emisor,
                punto_emision=punto_emision,
                codigo_establecimiento=cod_estab,
                codigo_punto_emision=cod_pto,
                direccion_establecimiento=dir_estab,
                secuencial=str(secuencial).zfill(9),
                clave_acceso=clave_acceso,
                referencia_externa=referencia_externa,
                tipo_identificacion_comprador=tipo_id,
                identificacion_comprador=identificacion,
                razon_social_comprador=razon_social,
                direccion_comprador=direccion,
                email_comprador=email_comprador,
                telefono_comprador=telefono_comprador,
                total_sin_impuestos=totales['total_sin_impuestos'],
                total_iva=totales['total_iva'],
                importe_total=totales['importe_total'],
                payload_original=payload_guardar,
            )
        except IntegrityError:
            existente = Comprobante.objects.get(emisor=emisor, referencia_externa=referencia_externa)
            return _serializar_resultado(existente)

        detalles_creados = []
        for calculo in lineas_calculadas:
            item = calculo['_original']
            detalle = DetalleComprobante.objects.create(
                comprobante=comprobante,
                codigo_principal=str(item['codigo']),
                descripcion=str(item['descripcion']),
                cantidad=calculo['cantidad'],
                precio_unitario_sin_impuesto=calculo['precio_unitario_sin_impuesto'],
                descuento=calculo['descuento'],
                precio_total_sin_impuesto=calculo['precio_total_sin_impuesto'],
                codigo_porcentaje_iva=calculo['codigo_porcentaje_iva'],
                tarifa_iva=calculo['tarifa_iva'],
                valor_iva=calculo['valor_iva'],
            )
            detalles_creados.append(detalle)

    # --- 5. Armar XML, firmar, enviar al SRI (fuera de la transaccion DB) ---
    xml_sin_firmar = construir_xml_factura(
        emisor=emisor,
        comprobante=comprobante,
        detalles=detalles_creados,
        resumen_por_tarifa=totales['resumen_por_tarifa'],
        formas_pago=formas_pago_sri,
    )
    comprobante.xml_generado = xml_sin_firmar

    try:
        p12_bytes = descifrar_bytes(bytes(emisor.certificado_p12))
        password = descifrar_texto(emisor.certificado_password_cifrada)
        xml_firmado = firmar_xades_bes(xml_sin_firmar, p12_bytes, password)
    except Exception as exc:
        comprobante.estado = Comprobante.ESTADO_ERROR
        comprobante.mensaje_error = f'Error al firmar: {exc}'
        comprobante.save()
        raise EmisionError(f'Error al firmar el comprobante: {exc}', codigo='error_firma')

    comprobante.xml_firmado = xml_firmado
    comprobante.estado = Comprobante.ESTADO_FIRMADO
    comprobante.save()

    resultado_sri = procesar_comprobante_completo(
        xml_firmado=xml_firmado,
        clave_acceso=clave_acceso,
        ambiente=emisor.ambiente,
    )

    _aplicar_resultado_sri(comprobante, resultado_sri)

    return _serializar_resultado(comprobante)


def reintentar_comprobante(comprobante: Comprobante) -> dict:
    """Punto de entrada publico para reintentar autorizacion desde API o Portal Web."""
    if not comprobante.emisor.activo:
        raise EmisionError(
            'La cuenta de este emisor se encuentra suspendida.',
            codigo='emisor_suspendido',
        )
    if comprobante.estado == Comprobante.ESTADO_AUTORIZADO:
        return _serializar_resultado(comprobante)
    return _reintentar_existente(comprobante)


def _reintentar_existente(comprobante: Comprobante) -> dict:
    """
    Retoma un comprobante que quedo sin autorizar conservando su secuencial
    y clave de acceso originales.
    """
    emisor = comprobante.emisor

    if not comprobante.xml_firmado:
        _validar_emisor_habilitado(emisor)

        xml_sin_firmar = comprobante.xml_generado
        if not xml_sin_firmar:
            detalles = list(comprobante.detalles.all())
            resumen_por_tarifa = _resumen_desde_detalles(detalles)
            formas_pago_sri = []
            for p in comprobante.payload_original.get('pagos', []):
                fp = {
                    'codigo': FORMAS_PAGO_SRI.get(str(p.get('forma_pago', '')), '01'),
                    'total': p['total'],
                }
                if p.get('plazo'):
                    fp['plazo'] = p['plazo']
                    fp['unidad_tiempo'] = p.get('unidad_tiempo', 'dias')
                formas_pago_sri.append(fp)

            xml_sin_firmar = construir_xml_factura(
                emisor=emisor,
                comprobante=comprobante,
                detalles=detalles,
                resumen_por_tarifa=resumen_por_tarifa,
                formas_pago=formas_pago_sri,
            )
            comprobante.xml_generado = xml_sin_firmar

        try:
            p12_bytes = descifrar_bytes(bytes(emisor.certificado_p12))
            password = descifrar_texto(emisor.certificado_password_cifrada)
            xml_firmado = firmar_xades_bes(xml_sin_firmar, p12_bytes, password)
        except Exception as exc:
            comprobante.estado = Comprobante.ESTADO_ERROR
            comprobante.mensaje_error = f'Error al firmar: {exc}'
            comprobante.save()
            raise EmisionError(f'Error al firmar el comprobante: {exc}', codigo='error_firma')

        comprobante.xml_firmado = xml_firmado
        comprobante.estado = Comprobante.ESTADO_FIRMADO
        comprobante.save()
    else:
        xml_firmado = comprobante.xml_firmado

    resultado_sri = procesar_comprobante_completo(
        xml_firmado=xml_firmado,
        clave_acceso=comprobante.clave_acceso,
        ambiente=emisor.ambiente,
    )
    _aplicar_resultado_sri(comprobante, resultado_sri)
    return _serializar_resultado(comprobante)


def _resumen_desde_detalles(detalles):
    """Reconstruye el resumen por tarifa de IVA a partir de DetalleComprobante ya guardados."""
    resumen = {}
    for d in detalles:
        cod = d.codigo_porcentaje_iva
        if cod not in resumen:
            resumen[cod] = {
                'codigo_porcentaje': cod,
                'base_imponible': Decimal('0.00'),
                'valor': Decimal('0.00'),
            }
        resumen[cod]['base_imponible'] += d.precio_total_sin_impuesto
        resumen[cod]['valor'] += d.valor_iva
    return list(resumen.values())


def _aplicar_resultado_sri(comprobante: Comprobante, resultado_sri: dict):
    from django.utils.dateparse import parse_datetime

    estado_final = resultado_sri.get('estado_final')

    if estado_final == 'AUTORIZADO':
        comprobante.estado = Comprobante.ESTADO_AUTORIZADO
        comprobante.numero_autorizacion = resultado_sri.get('numero_autorizacion', '')
        comprobante.xml_firmado = resultado_sri.get('comprobante_autorizado') or comprobante.xml_firmado
        comprobante.mensaje_error = ''

        fecha_texto = resultado_sri.get('fecha_autorizacion')
        if fecha_texto:
            fecha_parseada = parse_datetime(fecha_texto)
            if fecha_parseada:
                comprobante.fecha_autorizacion = fecha_parseada
    elif estado_final == 'NO_AUTORIZADO':
        comprobante.estado = Comprobante.ESTADO_NO_AUTORIZADO
        comprobante.mensaje_error = str(resultado_sri.get('mensajes', ''))
    elif estado_final == 'DEVUELTA':
        comprobante.estado = Comprobante.ESTADO_ERROR
        comprobante.mensaje_error = str(resultado_sri.get('mensajes', ''))
    else:  # EN_PROCESO, ERROR_CONEXION, etc.
        comprobante.estado = Comprobante.ESTADO_ENVIADO
        comprobante.mensaje_error = str(resultado_sri.get('mensajes', ''))

    comprobante.save()

    if comprobante.estado == Comprobante.ESTADO_AUTORIZADO and not comprobante.email_sent:
        from comprobantes.services.email_service import encolar_envio_correo_factura
        encolar_envio_correo_factura(comprobante)


def _serializar_resultado(comprobante: Comprobante) -> dict:
    return {
        'id': comprobante.id,
        'estado': comprobante.estado,
        'clave_acceso': comprobante.clave_acceso,
        'secuencial': comprobante.secuencial,
        'numero_autorizacion': comprobante.numero_autorizacion,
        'importe_total': str(comprobante.importe_total),
        'mensaje_error': comprobante.mensaje_error,
        'email_comprador': comprobante.email_comprador,
        'telefono_comprador': comprobante.telefono_comprador,
        'email_sent': comprobante.email_sent,
        'email_sent_at': comprobante.email_sent_at.isoformat() if comprobante.email_sent_at else None,
        'email_error': comprobante.email_error,
        'xml_firmado': comprobante.xml_firmado,
    }
