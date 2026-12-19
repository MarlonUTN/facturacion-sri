"""
Construye el XML de comprobantes electronicos segun la ficha tecnica del SRI:
  - Factura (codDoc=01, version 1.1.0)
  - Nota de Credito (codDoc=04, version 1.1.0)
a partir de un Emisor y los datos ya calculados de un Comprobante + sus DetalleComprobante.
"""

from decimal import Decimal
from django.conf import settings
from django.utils import timezone
from lxml import etree


def _sub(parent, tag, texto=''):
    el = etree.SubElement(parent, tag)
    el.text = str(texto)
    return el


def construir_xml_factura(emisor, comprobante, detalles, resumen_por_tarifa, formas_pago):
    """
    emisor: instancia de Emisor
    comprobante: instancia de Comprobante (con clave_acceso, secuencial, serie snapshot)
    detalles: lista de DetalleComprobante
    resumen_por_tarifa: lista de dicts {codigo_porcentaje, base_imponible, valor}
    formas_pago: lista de dicts {codigo, total, plazo?, unidad_tiempo?}

    Devuelve el XML como string (utf-8, sin firmar todavia).
    """
    factura = etree.Element('factura', id='comprobante', version='1.1.0')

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

    # ---- infoTributaria ----
    info_trib = etree.SubElement(factura, 'infoTributaria')
    _sub(info_trib, 'ambiente', emisor.ambiente)
    _sub(info_trib, 'tipoEmision', '1')
    _sub(info_trib, 'razonSocial', emisor.razon_social)
    if emisor.nombre_comercial:
        _sub(info_trib, 'nombreComercial', emisor.nombre_comercial)
    _sub(info_trib, 'ruc', emisor.ruc)
    _sub(info_trib, 'claveAcceso', comprobante.clave_acceso)
    _sub(info_trib, 'codDoc', '01')
    _sub(info_trib, 'estab', cod_estab)
    _sub(info_trib, 'ptoEmi', cod_pto)
    _sub(info_trib, 'secuencial', str(comprobante.secuencial).zfill(9))
    _sub(info_trib, 'dirMatriz', emisor.direccion_matriz)

    # ---- infoFactura ----
    total_descuento = sum((Decimal(str(d.descuento)) for d in detalles), Decimal('0.00'))

    info_factura = etree.SubElement(factura, 'infoFactura')
    _sub(info_factura, 'fechaEmision', timezone.localtime(comprobante.creado_en).strftime('%d/%m/%Y'))
    if dir_estab:
        _sub(info_factura, 'dirEstablecimiento', dir_estab)
    if emisor.contribuyente_especial:
        _sub(info_factura, 'contribuyenteEspecial', emisor.contribuyente_especial)
    _sub(info_factura, 'obligadoContabilidad', 'SI' if emisor.obligado_contabilidad else 'NO')
    _sub(info_factura, 'tipoIdentificacionComprador', comprobante.tipo_identificacion_comprador)
    _sub(info_factura, 'razonSocialComprador', comprobante.razon_social_comprador)
    _sub(info_factura, 'identificacionComprador', comprobante.identificacion_comprador)
    dir_comprador = (getattr(comprobante, 'direccion_comprador', '') or '').strip()
    if dir_comprador:
        _sub(info_factura, 'direccionComprador', dir_comprador)
    _sub(info_factura, 'totalSinImpuestos', f'{comprobante.total_sin_impuestos:.2f}')
    _sub(info_factura, 'totalDescuento', f'{total_descuento:.2f}')

    total_con_impuestos = etree.SubElement(info_factura, 'totalConImpuestos')
    for r in resumen_por_tarifa:
        ti = etree.SubElement(total_con_impuestos, 'totalImpuesto')
        _sub(ti, 'codigo', '2')  # 2 = IVA
        _sub(ti, 'codigoPorcentaje', r['codigo_porcentaje'])
        _sub(ti, 'baseImponible', f"{r['base_imponible']:.2f}")
        _sub(ti, 'valor', f"{r['valor']:.2f}")

    _sub(info_factura, 'propina', '0.00')
    _sub(info_factura, 'importeTotal', f'{comprobante.importe_total:.2f}')
    _sub(info_factura, 'moneda', 'DOLAR')

    pagos = etree.SubElement(info_factura, 'pagos')
    for fp in formas_pago:
        pago = etree.SubElement(pagos, 'pago')
        _sub(pago, 'formaPago', fp['codigo'])
        _sub(pago, 'total', f"{Decimal(str(fp['total'])):.2f}")
        if fp.get('plazo'):
            _sub(pago, 'plazo', fp['plazo'])
            _sub(pago, 'unidadTiempo', fp.get('unidad_tiempo', 'dias'))

    # ---- detalles ----
    detalles_el = etree.SubElement(factura, 'detalles')
    for d in detalles:
        detalle = etree.SubElement(detalles_el, 'detalle')
        _sub(detalle, 'codigoPrincipal', d.codigo_principal)
        _sub(detalle, 'descripcion', d.descripcion)
        _sub(detalle, 'cantidad', f'{d.cantidad:.6f}')
        _sub(detalle, 'precioUnitario', f'{d.precio_unitario_sin_impuesto:.6f}')
        _sub(detalle, 'descuento', f'{d.descuento:.2f}')
        _sub(detalle, 'precioTotalSinImpuesto', f'{d.precio_total_sin_impuesto:.2f}')

        impuestos = etree.SubElement(detalle, 'impuestos')
        impuesto = etree.SubElement(impuestos, 'impuesto')
        _sub(impuesto, 'codigo', '2')
        _sub(impuesto, 'codigoPorcentaje', d.codigo_porcentaje_iva)
        _sub(impuesto, 'tarifa', f'{d.tarifa_iva:.2f}')
        _sub(impuesto, 'baseImponible', f'{d.precio_total_sin_impuesto:.2f}')
        _sub(impuesto, 'valor', f'{d.valor_iva:.2f}')

    # ---- infoAdicional ----
    campos_adicionales = []
    if getattr(comprobante, 'email_comprador', ''):
        campos_adicionales.append(('Email', comprobante.email_comprador))
    if getattr(comprobante, 'telefono_comprador', ''):
        campos_adicionales.append(('Telefono', comprobante.telefono_comprador))
    if comprobante.referencia_externa:
        campos_adicionales.append(('ReferenciaPOS', comprobante.referencia_externa))

    if settings.DISTRIBUIDOR_RUC:
        campos_adicionales.append(('RUC Proveedor Sistema', settings.DISTRIBUIDOR_RUC))

    if leyenda_regimen:
        campos_adicionales.append(('Regimen', leyenda_regimen))

    if campos_adicionales:
        info_adicional = etree.SubElement(factura, 'infoAdicional')
        for nombre, valor in campos_adicionales:
            campo = etree.SubElement(info_adicional, 'campoAdicional', nombre=nombre)
            campo.text = valor

    return etree.tostring(
        factura, xml_declaration=True, encoding='UTF-8', standalone=True
    ).decode('utf-8')


def construir_xml_nota_credito(emisor, comprobante, detalles, resumen_por_tarifa):
    """
    Construye el XML oficial de una Nota de Crédito (codDoc='04', version='1.1.0')
    respetando estrictamente el orden de secuencia XSD (NotaCredito_V1.1.0.xsd).
    """
    nota_credito = etree.Element('notaCredito', id='comprobante', version='1.1.0')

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

    # ---- infoTributaria ----
    info_trib = etree.SubElement(nota_credito, 'infoTributaria')
    _sub(info_trib, 'ambiente', emisor.ambiente)
    _sub(info_trib, 'tipoEmision', '1')
    _sub(info_trib, 'razonSocial', emisor.razon_social)
    if emisor.nombre_comercial:
        _sub(info_trib, 'nombreComercial', emisor.nombre_comercial)
    _sub(info_trib, 'ruc', emisor.ruc)
    _sub(info_trib, 'claveAcceso', comprobante.clave_acceso)
    _sub(info_trib, 'codDoc', '04')
    _sub(info_trib, 'estab', cod_estab)
    _sub(info_trib, 'ptoEmi', cod_pto)
    _sub(info_trib, 'secuencial', str(comprobante.secuencial).zfill(9))
    _sub(info_trib, 'dirMatriz', emisor.direccion_matriz)

    # ---- infoNotaCredito (secuencia XSD estricta NotaCredito_V1.1.0.xsd) ----
    info_nc = etree.SubElement(nota_credito, 'infoNotaCredito')
    _sub(info_nc, 'fechaEmision', timezone.localtime(comprobante.creado_en).strftime('%d/%m/%Y'))
    if dir_estab:
        _sub(info_nc, 'dirEstablecimiento', dir_estab)
    _sub(info_nc, 'tipoIdentificacionComprador', comprobante.tipo_identificacion_comprador)
    _sub(info_nc, 'razonSocialComprador', comprobante.razon_social_comprador)
    _sub(info_nc, 'identificacionComprador', comprobante.identificacion_comprador)
    if emisor.contribuyente_especial:
        _sub(info_nc, 'contribuyenteEspecial', emisor.contribuyente_especial)
    _sub(info_nc, 'obligadoContabilidad', 'SI' if emisor.obligado_contabilidad else 'NO')

    cod_doc_mod = getattr(comprobante, 'cod_doc_modificado', '') or '01'
    num_doc_mod = getattr(comprobante, 'num_doc_modificado', '')
    fecha_sustento = getattr(comprobante, 'fecha_emision_doc_sustento', None)
    if fecha_sustento:
        fecha_sustento_str = fecha_sustento.strftime('%d/%m/%Y')
    else:
        fecha_sustento_str = timezone.localtime(comprobante.creado_en).strftime('%d/%m/%Y')

    _sub(info_nc, 'codDocModificado', cod_doc_mod)
    _sub(info_nc, 'numDocModificado', num_doc_mod)
    _sub(info_nc, 'fechaEmisionDocSustento', fecha_sustento_str)
    _sub(info_nc, 'totalSinImpuestos', f'{comprobante.total_sin_impuestos:.2f}')
    _sub(info_nc, 'valorModificacion', f'{comprobante.importe_total:.2f}')
    _sub(info_nc, 'moneda', 'DOLAR')

    total_con_impuestos = etree.SubElement(info_nc, 'totalConImpuestos')
    for r in resumen_por_tarifa:
        ti = etree.SubElement(total_con_impuestos, 'totalImpuesto')
        _sub(ti, 'codigo', '2')  # 2 = IVA
        _sub(ti, 'codigoPorcentaje', r['codigo_porcentaje'])
        _sub(ti, 'baseImponible', f"{r['base_imponible']:.2f}")
        _sub(ti, 'valor', f"{r['valor']:.2f}")

    motivo = (getattr(comprobante, 'motivo_modificacion', '') or 'DEVOLUCION').strip()[:300]
    _sub(info_nc, 'motivo', motivo)

    # ---- detalles ----
    detalles_el = etree.SubElement(nota_credito, 'detalles')
    for d in detalles:
        detalle = etree.SubElement(detalles_el, 'detalle')
        _sub(detalle, 'codigoInterno', d.codigo_principal)
        _sub(detalle, 'descripcion', d.descripcion)
        _sub(detalle, 'cantidad', f'{d.cantidad:.6f}')
        _sub(detalle, 'precioUnitario', f'{d.precio_unitario_sin_impuesto:.6f}')
        _sub(detalle, 'descuento', f'{d.descuento:.2f}')
        _sub(detalle, 'precioTotalSinImpuesto', f'{d.precio_total_sin_impuesto:.2f}')

        impuestos = etree.SubElement(detalle, 'impuestos')
        impuesto = etree.SubElement(impuestos, 'impuesto')
        _sub(impuesto, 'codigo', '2')
        _sub(impuesto, 'codigoPorcentaje', d.codigo_porcentaje_iva)
        _sub(impuesto, 'tarifa', f'{d.tarifa_iva:.2f}')
        _sub(impuesto, 'baseImponible', f'{d.precio_total_sin_impuesto:.2f}')
        _sub(impuesto, 'valor', f'{d.valor_iva:.2f}')

    # ---- infoAdicional ----
    campos_adicionales = []
    if getattr(comprobante, 'email_comprador', ''):
        campos_adicionales.append(('Email', comprobante.email_comprador))
    if getattr(comprobante, 'telefono_comprador', ''):
        campos_adicionales.append(('Telefono', comprobante.telefono_comprador))
    if comprobante.referencia_externa:
        campos_adicionales.append(('ReferenciaPOS', comprobante.referencia_externa))
    if settings.DISTRIBUIDOR_RUC:
        campos_adicionales.append(('RUC Proveedor Sistema', settings.DISTRIBUIDOR_RUC))
    if leyenda_regimen:
        campos_adicionales.append(('Regimen', leyenda_regimen))

    if campos_adicionales:
        info_adicional = etree.SubElement(nota_credito, 'infoAdicional')
        for nombre, valor in campos_adicionales:
            campo = etree.SubElement(info_adicional, 'campoAdicional', nombre=nombre)
            campo.text = valor

    return etree.tostring(
        nota_credito, xml_declaration=True, encoding='UTF-8', standalone=True
    ).decode('utf-8')
