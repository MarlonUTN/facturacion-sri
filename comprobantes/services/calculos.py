"""
Calculos de linea de venta para el SRI.

CONTRATO POS: el POS manda el precio unitario SIN IVA (precio base, antes
de impuestos) y el booleano `tiene_iva` (True -> 15%, False -> 0%).
CONTRATO PORTAL WEB: ademas de `tiene_iva`, el motor soporta indicar
explicitamente `codigo_porcentaje_iva` segun la tabla vigente del SRI:
    '0' -> 0%
    '4' -> 15%
    '5' -> 5%
    '6' -> No objeto de impuesto (0%)
    '7' -> Exento de IVA (0%)
    '8' -> IVA diferenciado 8%
"""

from decimal import Decimal, ROUND_HALF_UP

TARIFA_IVA = Decimal('15.00')
CODIGO_PORCENTAJE_IVA_15 = '4'
CODIGO_PORCENTAJE_IVA_0 = '0'

CATALOGO_TARIFAS_IVA = {
    '0': Decimal('0.00'),
    '2': Decimal('12.00'),
    '3': Decimal('14.00'),
    '4': Decimal('15.00'),
    '5': Decimal('5.00'),
    '6': Decimal('0.00'),
    '7': Decimal('0.00'),
    '8': Decimal('8.00'),
}

ETIQUETAS_TARIFAS_IVA = {
    '4': 'IVA 15%',
    '0': 'IVA 0%',
    '5': 'IVA 5%',
    '6': 'No objeto de IVA',
    '7': 'Exento de IVA',
    '8': 'IVA 8%',
}

DOS_DECIMALES = Decimal('0.01')


def _redondear(valor, exp=DOS_DECIMALES):
    return Decimal(valor).quantize(exp, rounding=ROUND_HALF_UP)


def calcular_linea(
    precio_unitario_sin_impuesto,
    cantidad,
    tiene_iva=None,
    descuento=0,
    *,
    codigo_porcentaje_iva=None,
):
    """
    Calcula importes e IVA de una linea de factura.
    Acepta `codigo_porcentaje_iva` explicito (catalogo web) o el booleano
    `tiene_iva` (contrato POS).
    """
    precio_unitario_sin_impuesto = _redondear(
        Decimal(str(precio_unitario_sin_impuesto)), Decimal('0.000001')
    )
    cantidad = Decimal(str(cantidad))
    descuento = _redondear(Decimal(str(descuento)))

    if codigo_porcentaje_iva is not None and str(codigo_porcentaje_iva) != '':
        codigo_porcentaje = str(codigo_porcentaje_iva)
        if codigo_porcentaje not in CATALOGO_TARIFAS_IVA:
            raise ValueError(f"Código de porcentaje IVA '{codigo_porcentaje}' no válido.")
        tarifa = CATALOGO_TARIFAS_IVA[codigo_porcentaje]
    elif tiene_iva is not None:
        codigo_porcentaje = CODIGO_PORCENTAJE_IVA_15 if bool(tiene_iva) else CODIGO_PORCENTAJE_IVA_0
        tarifa = TARIFA_IVA if bool(tiene_iva) else Decimal('0.00')
    else:
        raise KeyError('tiene_iva')

    precio_total_sin_impuesto = _redondear(
        precio_unitario_sin_impuesto * cantidad - descuento
    )
    valor_iva = _redondear(precio_total_sin_impuesto * tarifa / Decimal('100'))

    return {
        'cantidad': cantidad,
        'precio_unitario_sin_impuesto': precio_unitario_sin_impuesto,
        'precio_total_sin_impuesto': precio_total_sin_impuesto,
        'codigo_porcentaje_iva': codigo_porcentaje,
        'tarifa_iva': tarifa,
        'valor_iva': valor_iva,
        'descuento': descuento,
    }


def calcular_totales(lineas_calculadas):
    """
    lineas_calculadas: lista de dicts devueltos por calcular_linea.
    Devuelve totales generales y el resumen agrupado por tarifa de IVA
    (el XML pide un totalImpuesto por cada codigoPorcentaje distinto).
    """
    total_sin_impuestos = sum(
        (l['precio_total_sin_impuesto'] for l in lineas_calculadas), Decimal('0.00')
    )
    total_descuento = sum(
        (l['descuento'] for l in lineas_calculadas), Decimal('0.00')
    )
    total_iva = sum(
        (l['valor_iva'] for l in lineas_calculadas), Decimal('0.00')
    )
    importe_total = _redondear(total_sin_impuestos + total_iva)

    resumen_por_tarifa = {}
    for l in lineas_calculadas:
        cod = l['codigo_porcentaje_iva']
        if cod not in resumen_por_tarifa:
            resumen_por_tarifa[cod] = {
                'codigo_porcentaje': cod,
                'base_imponible': Decimal('0.00'),
                'valor': Decimal('0.00'),
            }
        resumen_por_tarifa[cod]['base_imponible'] += l['precio_total_sin_impuesto']
        resumen_por_tarifa[cod]['valor'] += l['valor_iva']

    return {
        'total_sin_impuestos': _redondear(total_sin_impuestos),
        'total_descuento': _redondear(total_descuento),
        'total_iva': _redondear(total_iva),
        'importe_total': importe_total,
        'resumen_por_tarifa': list(resumen_por_tarifa.values()),
    }
