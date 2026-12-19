from rest_framework import serializers


class ClienteSerializer(serializers.Serializer):
    tipo_identificacion = serializers.CharField(max_length=2, default='07')
    identificacion = serializers.CharField(max_length=20, default='9999999999999')
    razon_social = serializers.CharField(max_length=300, default='CONSUMIDOR FINAL')
    direccion = serializers.CharField(max_length=300, required=False, allow_blank=True, allow_null=True, default='')
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True, default='')
    telefono = serializers.CharField(max_length=30, required=False, allow_blank=True, allow_null=True, default='')

    def validate_direccion(self, value):
        return value or ''

    def validate_email(self, value):
        return (value or '').strip()

    def validate_telefono(self, value):
        return (value or '').strip()


class ItemVentaSerializer(serializers.Serializer):
    codigo = serializers.CharField(max_length=25)
    descripcion = serializers.CharField(max_length=300)
    cantidad = serializers.DecimalField(max_digits=12, decimal_places=6)
    precio_unitario_sin_impuesto = serializers.DecimalField(max_digits=12, decimal_places=6)
    tiene_iva = serializers.BooleanField()
    descuento = serializers.DecimalField(max_digits=12, decimal_places=2, default=0)


class PagoSerializer(serializers.Serializer):
    forma_pago = serializers.CharField()
    total = serializers.DecimalField(max_digits=12, decimal_places=2)
    plazo = serializers.IntegerField(required=False, allow_null=True)
    unidad_tiempo = serializers.ChoiceField(choices=['dias', 'meses'], required=False)


class EmitirComprobanteSerializer(serializers.Serializer):
    """
    Contrato generico que cualquier POS debe cumplir para pedirle a
    este microservicio que emita una factura. No conoce nada
    especifico de ningun sistema en particular -- por eso es
    reutilizable para vender el servicio a otros negocios despues.
    """
    referencia_externa = serializers.CharField(max_length=100, required=False, allow_blank=True)
    cliente = ClienteSerializer(required=False)
    items = ItemVentaSerializer(many=True)
    pagos = PagoSerializer(many=True)


class ClienteNotaCreditoSerializer(serializers.Serializer):
    tipo_identificacion = serializers.CharField(max_length=2, required=False, allow_blank=True, default='')
    identificacion = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    razon_social = serializers.CharField(max_length=300, required=False, allow_blank=True, default='')
    direccion = serializers.CharField(max_length=300, required=False, allow_blank=True, allow_null=True, default='')
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True, default='')
    telefono = serializers.CharField(max_length=30, required=False, allow_blank=True, allow_null=True, default='')

    def validate_direccion(self, value):
        return value or ''

    def validate_email(self, value):
        return (value or '').strip()

    def validate_telefono(self, value):
        return (value or '').strip()


class ItemNotaCreditoSerializer(serializers.Serializer):
    codigo = serializers.CharField(max_length=25)
    descripcion = serializers.CharField(max_length=300)
    cantidad = serializers.DecimalField(max_digits=12, decimal_places=6)
    precio_unitario_sin_impuesto = serializers.DecimalField(max_digits=12, decimal_places=6)
    tiene_iva = serializers.BooleanField(required=False, allow_null=True, default=None)
    codigo_porcentaje_iva = serializers.CharField(max_length=4, required=False, allow_blank=True, default='')
    descuento = serializers.DecimalField(max_digits=12, decimal_places=2, default=0)

    def validate(self, attrs):
        tiene_iva = attrs.get('tiene_iva')
        cod_iva = (attrs.get('codigo_porcentaje_iva') or '').strip()
        if tiene_iva is None and not cod_iva:
            raise serializers.ValidationError(
                'Cada ítem debe especificar "tiene_iva" (booleano) o "codigo_porcentaje_iva" (ej. "4" o "0").'
            )
        attrs['codigo_porcentaje_iva'] = cod_iva or None
        return attrs


class EmitirNotaCreditoSerializer(serializers.Serializer):
    """
    Contrato REST API para emitir una Nota de Crédito (codDoc='04') desde el POS:
      - Devolución total rápida: enviar `factura_id` (o `factura_referencia_externa`)
        + `motivo` (sin `items`, acredita automáticamente el 100% de la factura).
      - Devolución parcial: igual que arriba, indicando en `items` solo los productos
        y cantidades devueltas.
      - Factura externa: enviar `num_doc_modificado`, `fecha_emision_doc_sustento`,
        `cliente`, `motivo` e `items`.
    """
    referencia_externa = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    factura_id = serializers.IntegerField(required=False, allow_null=True)
    factura_referencia_externa = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    num_doc_modificado = serializers.CharField(max_length=17, required=False, allow_blank=True, default='')
    fecha_emision_doc_sustento = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    motivo = serializers.CharField(max_length=300, required=True, allow_blank=True)
    cliente = ClienteNotaCreditoSerializer(required=False)
    items = ItemNotaCreditoSerializer(many=True, required=False)


class ReenviarCorreoSerializer(serializers.Serializer):
    """
    Body opcional para POST /api/comprobantes/<id>/reenviar-correo/.
    Si 'email' no se envia, se usa comprobante.email_comprador.
    """
    email = serializers.EmailField(required=False, allow_blank=False)

    def validate_email(self, value):
        return value.strip()
