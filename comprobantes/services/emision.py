from datetime import date, datetime
from decimal import Decimal
import re
from django.db import transaction, IntegrityError
from django.utils import timezone

from comprobantes.models import Comprobante, DetalleComprobante
from comprobantes.services.calculos import calcular_linea, calcular_totales
from comprobantes.services.clave_acceso import generar_clave_acceso
from comprobantes.services.xml_builder import (
    construir_xml_factura,
    construir_xml_nota_credito,
)
from comprobantes.services.firmador_xades import firmar_xades_bes
from comprobantes.services.sri_client import procesar_comprobante_completo
from core.crypto import descifrar_bytes, descifrar_texto

REGEX_NUM_DOC_MODIFICADO = re.compile(r'^\d{3}-\d{3}-\d{9}$')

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
            if existente.tipo_comprobante != Comprobante.TIPO_FACTURA:
                raise EmisionError(
                    'La referencia externa indicada ya pertenece a una Nota de Crédito.',
                    codigo='referencia_conflicto_tipo',
                )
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


def _parsear_fecha_sustento(valor) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    texto = str(valor or '').strip()
    if not texto:
        raise EmisionError(
            'Debe indicar la fecha de emisión de la factura modificada.',
            codigo='fecha_sustento_invalida',
        )
    for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
        try:
            return datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    raise EmisionError(
        'Formato de fecha de emisión del documento sustento inválido (use YYYY-MM-DD o DD/MM/YYYY).',
        codigo='fecha_sustento_invalida',
    )


def _buscar_factura_local_por_numero(emisor, num_doc: str) -> Comprobante | None:
    if not REGEX_NUM_DOC_MODIFICADO.match(num_doc):
        return None
    cod_estab, cod_pto, sec = num_doc.split('-')
    return (
        Comprobante.objects.select_related('punto_emision__establecimiento')
        .prefetch_related('detalles')
        .filter(
            emisor=emisor,
            tipo_comprobante=Comprobante.TIPO_FACTURA,
            codigo_establecimiento=cod_estab,
            codigo_punto_emision=cod_pto,
            secuencial=sec,
        )
        .first()
    )


def emitir_nota_credito(emisor, payload: dict, punto_emision=None) -> dict:
    """
    Punto de entrada unico para emitir una Nota de Crédito (codDoc='04'),
    tanto desde la API REST del POS como desde el Portal Web.

    Soporta:
      1) Referenciar una factura emitida en este microservicio (por `factura_id`,
         `factura_referencia_externa` o coincidencia de `num_doc_modificado`):
         - Hereda automaticamente los datos del comprador si no se envian.
         - Si no se envian `items`, toma el 100% de las lineas de la factura
           original (devolucion / cancelacion total).
         - Valida que la factura este AUTORIZADA, no sea Consumidor Final y que
           el monto acumulado de Notas de Crédito no supere el total facturado.
      2) Referenciar una factura externa (ej. sistema previo) indicando
         `num_doc_modificado` (001-001-000000123), `fecha_emision_doc_sustento`,
         `cliente` (identificado, no Consumidor Final), `motivo` e `items`.
    """
    if not emisor.activo:
        raise EmisionError(
            'La cuenta de este emisor se encuentra suspendida.',
            codigo='emisor_suspendido',
        )

    referencia_externa = (payload.get('referencia_externa') or '').strip()
    if referencia_externa:
        existente = Comprobante.objects.filter(
            emisor=emisor, referencia_externa=referencia_externa
        ).first()
        if existente:
            if existente.tipo_comprobante != Comprobante.TIPO_NOTA_CREDITO:
                raise EmisionError(
                    'La referencia externa indicada ya pertenece a una Factura.',
                    codigo='referencia_conflicto_tipo',
                )
            if existente.estado == Comprobante.ESTADO_AUTORIZADO:
                return _serializar_resultado(existente)
            return _reintentar_existente(existente)

    _validar_emisor_habilitado(emisor)

    motivo = (payload.get('motivo') or '').strip()
    if not motivo:
        raise EmisionError(
            'Debe indicar el motivo de la Nota de Crédito (ej. Devolución de mercadería).',
            codigo='sin_motivo',
        )
    if len(motivo) > 300:
        raise EmisionError(
            'El motivo no puede superar los 300 caracteres.',
            codigo='motivo_muy_largo',
        )

    # --- 1. Resolver factura sustento (interna o externa) ---
    factura_id = payload.get('factura_id')
    factura_ref = (payload.get('factura_referencia_externa') or '').strip()
    num_doc_raw = (payload.get('num_doc_modificado') or '').strip()

    factura_origen = None
    if factura_id is not None and str(factura_id).strip() != '':
        factura_origen = (
            Comprobante.objects.select_related('punto_emision__establecimiento')
            .prefetch_related('detalles')
            .filter(pk=factura_id, emisor=emisor)
            .first()
        )
        if factura_origen is None:
            raise EmisionError(
                'No se encontró la factura original indicada para este emisor.',
                codigo='factura_no_encontrada',
            )
    elif factura_ref:
        factura_origen = (
            Comprobante.objects.select_related('punto_emision__establecimiento')
            .prefetch_related('detalles')
            .filter(
                emisor=emisor,
                referencia_externa=factura_ref,
                tipo_comprobante=Comprobante.TIPO_FACTURA,
            )
            .first()
        )
        if factura_origen is None:
            raise EmisionError(
                f"No se encontró ninguna factura con referencia_externa '{factura_ref}'.",
                codigo='factura_no_encontrada',
            )
    elif num_doc_raw:
        factura_origen = _buscar_factura_local_por_numero(emisor, num_doc_raw)

    cliente_in = payload.get('cliente') or {}

    if factura_origen is not None:
        if factura_origen.tipo_comprobante != Comprobante.TIPO_FACTURA:
            raise EmisionError(
                'Solo se puede emitir una Nota de Crédito sobre una Factura (codDoc=01).',
                codigo='documento_sustento_invalido',
            )
        if factura_origen.estado != Comprobante.ESTADO_AUTORIZADO:
            raise EmisionError(
                f'La factura {factura_origen.numero_comprobante} no está AUTORIZADA '
                f'(estado actual: {factura_origen.estado}).',
                codigo='factura_no_autorizada',
            )
        if factura_origen.es_comprador_consumidor_final:
            raise EmisionError(
                'Por normativa del SRI, no se pueden emitir Notas de Crédito sobre facturas a CONSUMIDOR FINAL.',
                codigo='consumidor_final_no_permitido',
            )

        num_doc_modificado = factura_origen.numero_comprobante
        fecha_sustento = timezone.localtime(factura_origen.creado_en).date()

        id_cliente_in = (cliente_in.get('identificacion') or '').strip()
        if id_cliente_in and id_cliente_in != factura_origen.identificacion_comprador:
            raise EmisionError(
                f'La identificación enviada ({id_cliente_in}) no coincide con el comprador '
                f'de la factura original ({factura_origen.identificacion_comprador}).',
                codigo='cliente_no_coincide',
            )

        tipo_id = factura_origen.tipo_identificacion_comprador
        identificacion = factura_origen.identificacion_comprador
        razon_social = (cliente_in.get('razon_social') or '').strip() or factura_origen.razon_social_comprador
        direccion = (
            cliente_in.get('direccion')
            if cliente_in.get('direccion') is not None and str(cliente_in.get('direccion')).strip() != ''
            else factura_origen.direccion_comprador
        ) or ''
        email_comprador = (
            (cliente_in.get('email') or '').strip() or factura_origen.email_comprador or ''
        )
        telefono_comprador = (
            (cliente_in.get('telefono') or '').strip() or factura_origen.telefono_comprador or ''
        )
    else:
        if not REGEX_NUM_DOC_MODIFICADO.match(num_doc_raw):
            raise EmisionError(
                'Debe indicar el número de la factura modificada con formato 001-001-000000001 '
                '(o pasar factura_id / factura_referencia_externa).',
                codigo='num_doc_modificado_invalido',
            )
        num_doc_modificado = num_doc_raw
        fecha_sustento = _parsear_fecha_sustento(payload.get('fecha_emision_doc_sustento'))
        hoy_local = timezone.localdate()
        if fecha_sustento > hoy_local:
            raise EmisionError(
                'La fecha de emisión de la factura sustento no puede ser futura.',
                codigo='fecha_sustento_invalida',
            )

        tipo_id = (cliente_in.get('tipo_identificacion') or '').strip()
        identificacion = (cliente_in.get('identificacion') or '').strip()
        razon_social = (cliente_in.get('razon_social') or '').strip()
        direccion = (cliente_in.get('direccion') or '').strip()
        email_comprador = (cliente_in.get('email') or '').strip()
        telefono_comprador = (cliente_in.get('telefono') or '').strip()

        if not tipo_id or not identificacion or not razon_social:
            raise EmisionError(
                'Para emitir una Nota de Crédito sobre una factura externa debes enviar los datos del cliente.',
                codigo='sin_cliente',
            )
        if (
            tipo_id == '07'
            or identificacion == '9999999999999'
            or razon_social.upper() == 'CONSUMIDOR FINAL'
        ):
            raise EmisionError(
                'Por normativa del SRI, no se pueden emitir Notas de Crédito a CONSUMIDOR FINAL.',
                codigo='consumidor_final_no_permitido',
            )

    # --- 2. Punto de emision ---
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
    elif (
        factura_origen is not None
        and factura_origen.punto_emision is not None
        and factura_origen.punto_emision.activo
        and factura_origen.punto_emision.establecimiento.activo
    ):
        punto_emision = factura_origen.punto_emision
    else:
        punto_emision = emisor.obtener_o_crear_punto_emision_principal()

    # --- 3. Items (devolucion parcial o total automatica desde factura_origen) ---
    items = payload.get('items') or []
    if not items and factura_origen is not None:
        items = [
            {
                'codigo': d.codigo_principal,
                'descripcion': d.descripcion,
                'cantidad': d.cantidad,
                'precio_unitario_sin_impuesto': d.precio_unitario_sin_impuesto,
                'descuento': d.descuento,
                'codigo_porcentaje_iva': d.codigo_porcentaje_iva,
            }
            for d in factura_origen.detalles.all()
        ]

    if not items:
        raise EmisionError(
            'La Nota de Crédito debe incluir al menos un ítem a devolver/acreditar.',
            codigo='sin_items',
        )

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

        if calculo['cantidad'] <= Decimal('0') or calculo['precio_unitario_sin_impuesto'] <= Decimal('0'):
            raise EmisionError(
                'La cantidad y el precio unitario de cada ítem deben ser mayores a 0.',
                codigo='item_invalido',
            )
        if calculo['descuento'] < Decimal('0') or calculo['precio_total_sin_impuesto'] < Decimal('0'):
            raise EmisionError(
                'El descuento no puede ser negativo ni superar el subtotal del ítem.',
                codigo='item_invalido',
            )
        calculo['_original'] = item
        lineas_calculadas.append(calculo)

    totales = calcular_totales(lineas_calculadas)
    if totales['importe_total'] <= Decimal('0.00'):
        raise EmisionError(
            'El valor total de la Nota de Crédito debe ser mayor a $0.00.',
            codigo='monto_invalido',
        )

    if factura_origen is not None and totales['importe_total'] > factura_origen.saldo_disponible_nc:
        raise EmisionError(
            f"El total de la Nota de Crédito (${totales['importe_total']:.2f}) supera el saldo "
            f"disponible de la factura {factura_origen.numero_comprobante} "
            f"(${factura_origen.saldo_disponible_nc:.2f}).",
            codigo='monto_excede_factura',
        )

    cod_estab = punto_emision.establecimiento.codigo
    cod_pto = punto_emision.codigo
    dir_estab = (
        punto_emision.establecimiento.direccion
        or emisor.direccion_establecimiento
        or emisor.direccion_matriz
    )

    payload_guardar = {
        **dict(payload),
        'tipo_comprobante': Comprobante.TIPO_NOTA_CREDITO,
        'num_doc_modificado': num_doc_modificado,
        'fecha_emision_doc_sustento': fecha_sustento.isoformat(),
        'motivo': motivo,
    }

    # --- 4. Secuencial NC + clave de acceso (transaccion atomica con lock) ---
    with transaction.atomic():
        if factura_origen is not None:
            factura_locked = Comprobante.objects.select_for_update().get(pk=factura_origen.pk)
            if totales['importe_total'] > factura_locked.saldo_disponible_nc:
                raise EmisionError(
                    f"El total de la Nota de Crédito (${totales['importe_total']:.2f}) supera el saldo "
                    f"disponible de la factura {factura_locked.numero_comprobante} "
                    f"(${factura_locked.saldo_disponible_nc:.2f}).",
                    codigo='monto_excede_factura',
                )

        secuencial = punto_emision.tomar_siguiente_secuencial_nota_credito()

        clave_acceso = generar_clave_acceso(
            fecha_emision=timezone.localdate(),
            ruc=emisor.ruc,
            ambiente=emisor.ambiente,
            codigo_establecimiento=cod_estab,
            codigo_punto_emision=cod_pto,
            secuencial=secuencial,
            tipo_comprobante=Comprobante.TIPO_NOTA_CREDITO,
        )

        try:
            comprobante = Comprobante.objects.create(
                emisor=emisor,
                tipo_comprobante=Comprobante.TIPO_NOTA_CREDITO,
                punto_emision=punto_emision,
                comprobante_modificado=factura_origen,
                cod_doc_modificado=Comprobante.TIPO_FACTURA,
                num_doc_modificado=num_doc_modificado,
                fecha_emision_doc_sustento=fecha_sustento,
                motivo_modificacion=motivo,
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

    # --- 5. Armar XML de Nota de Crédito, firmar XAdES-BES y enviar al SRI ---
    xml_sin_firmar = construir_xml_nota_credito(
        emisor=emisor,
        comprobante=comprobante,
        detalles=detalles_creados,
        resumen_por_tarifa=totales['resumen_por_tarifa'],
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
            if comprobante.tipo_comprobante == Comprobante.TIPO_NOTA_CREDITO:
                xml_sin_firmar = construir_xml_nota_credito(
                    emisor=emisor,
                    comprobante=comprobante,
                    detalles=detalles,
                    resumen_por_tarifa=resumen_por_tarifa,
                )
            else:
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
    data = {
        'id': comprobante.id,
        'tipo_comprobante': comprobante.tipo_comprobante,
        'numero_comprobante': comprobante.numero_comprobante,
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
    if comprobante.es_nota_credito:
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
    return data
