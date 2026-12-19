from decimal import Decimal
from django.db import models
from django.db.models import Sum
from django.core.serializers.json import DjangoJSONEncoder
from emisores.models import Emisor


class Comprobante(models.Model):
    """
    Un comprobante electronico ante el SRI:
      - Factura (codDoc='01')
      - Nota de Credito (codDoc='04')
    Puede originarse desde el POS via API o desde el Portal Web del Facturador.
    """

    TIPO_FACTURA = '01'
    TIPO_NOTA_CREDITO = '04'
    TIPO_CHOICES = [
        (TIPO_FACTURA, 'Factura'),
        (TIPO_NOTA_CREDITO, 'Nota de Crédito'),
    ]

    ESTADO_CREADO = 'CREADO'
    ESTADO_FIRMADO = 'FIRMADO'
    ESTADO_ENVIADO = 'ENVIADO'
    ESTADO_RECIBIDA = 'RECIBIDA'
    ESTADO_AUTORIZADO = 'AUTORIZADO'
    ESTADO_NO_AUTORIZADO = 'NO_AUTORIZADO'
    ESTADO_ERROR = 'ERROR'
    ESTADO_CHOICES = [
        (ESTADO_CREADO, 'Creado'),
        (ESTADO_FIRMADO, 'Firmado'),
        (ESTADO_ENVIADO, 'Enviado al SRI'),
        (ESTADO_RECIBIDA, 'Recibida por el SRI'),
        (ESTADO_AUTORIZADO, 'Autorizado'),
        (ESTADO_NO_AUTORIZADO, 'No autorizado'),
        (ESTADO_ERROR, 'Error'),
    ]

    emisor = models.ForeignKey(Emisor, on_delete=models.PROTECT, related_name='comprobantes')
    tipo_comprobante = models.CharField(
        max_length=2,
        choices=TIPO_CHOICES,
        default=TIPO_FACTURA,
        db_default=TIPO_FACTURA,
        db_index=True,
    )
    punto_emision = models.ForeignKey(
        'emisores.PuntoEmision',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='comprobantes',
    )

    # Documento sustento modificado (aplicable a Notas de Credito, codDoc='04')
    comprobante_modificado = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='notas_credito',
    )
    cod_doc_modificado = models.CharField(max_length=2, blank=True, default='', db_default='')
    num_doc_modificado = models.CharField(max_length=17, blank=True, default='', db_default='')
    fecha_emision_doc_sustento = models.DateField(null=True, blank=True)
    motivo_modificacion = models.CharField(max_length=300, blank=True, default='', db_default='')

    # Snapshot de la serie y sucursal al momento de emitir (inmutable ante cambios futuros)
    codigo_establecimiento = models.CharField(max_length=3, blank=True, default='', db_default='')
    codigo_punto_emision = models.CharField(max_length=3, blank=True, default='', db_default='')
    direccion_establecimiento = models.CharField(max_length=300, blank=True, default='', db_default='')

    secuencial = models.CharField(max_length=9)
    clave_acceso = models.CharField(max_length=49, unique=True)

    referencia_externa = models.CharField(max_length=100, blank=True, db_index=True)

    tipo_identificacion_comprador = models.CharField(max_length=2, default='07')
    identificacion_comprador = models.CharField(max_length=20, default='9999999999999')
    razon_social_comprador = models.CharField(max_length=300, default='CONSUMIDOR FINAL')
    direccion_comprador = models.CharField(max_length=300, blank=True)
    email_comprador = models.EmailField(max_length=254, blank=True)
    telefono_comprador = models.CharField(max_length=30, blank=True)

    total_sin_impuestos = models.DecimalField(max_digits=12, decimal_places=2)
    total_iva = models.DecimalField(max_digits=12, decimal_places=2)
    importe_total = models.DecimalField(max_digits=12, decimal_places=2)

    payload_original = models.JSONField(encoder=DjangoJSONEncoder)

    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default=ESTADO_CREADO)
    xml_generado = models.TextField(blank=True)
    xml_firmado = models.TextField(blank=True)
    numero_autorizacion = models.CharField(max_length=49, blank=True)
    fecha_autorizacion = models.DateTimeField(null=True, blank=True)
    mensaje_error = models.TextField(blank=True)

    email_sent = models.BooleanField(default=False)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    email_error = models.TextField(blank=True)

    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-creado_en']
        constraints = [
            models.UniqueConstraint(
                fields=['emisor', 'referencia_externa'],
                name='unico_por_emisor_y_referencia_externa',
                condition=models.Q(referencia_externa__gt=''),
            )
        ]

    def save(self, *args, **kwargs):
        if self.punto_emision_id:
            if not self.codigo_establecimiento:
                self.codigo_establecimiento = self.punto_emision.establecimiento.codigo
            if not self.codigo_punto_emision:
                self.codigo_punto_emision = self.punto_emision.codigo
            if not self.direccion_establecimiento:
                self.direccion_establecimiento = self.punto_emision.establecimiento.direccion
        elif self.emisor_id:
            if not self.codigo_establecimiento:
                self.codigo_establecimiento = self.emisor.codigo_establecimiento
            if not self.codigo_punto_emision:
                self.codigo_punto_emision = self.emisor.codigo_punto_emision
            if not self.direccion_establecimiento:
                self.direccion_establecimiento = (
                    self.emisor.direccion_establecimiento or self.emisor.direccion_matriz
                )
        super().save(*args, **kwargs)

    @property
    def numero_comprobante(self) -> str:
        cod_estab = self.codigo_establecimiento or self.emisor.codigo_establecimiento
        cod_pto = self.codigo_punto_emision or self.emisor.codigo_punto_emision
        return f'{cod_estab}-{cod_pto}-{str(self.secuencial).zfill(9)}'

    @property
    def es_factura(self) -> bool:
        return self.tipo_comprobante == self.TIPO_FACTURA

    @property
    def es_nota_credito(self) -> bool:
        return self.tipo_comprobante == self.TIPO_NOTA_CREDITO

    @property
    def etiqueta_tipo(self) -> str:
        return 'Nota de Crédito' if self.es_nota_credito else 'Factura'

    @property
    def titulo_ride(self) -> str:
        return 'NOTA DE CRÉDITO' if self.es_nota_credito else 'FACTURA'

    @property
    def es_comprador_consumidor_final(self) -> bool:
        return (
            self.tipo_identificacion_comprador == '07'
            or (self.identificacion_comprador or '').strip() == '9999999999999'
            or (self.razon_social_comprador or '').strip().upper() == 'CONSUMIDOR FINAL'
        )

    @property
    def monto_acreditado(self) -> Decimal:
        """Suma de Notas de Crédito AUTORIZADAS aplicadas sobre esta factura."""
        if not self.pk or not self.es_factura:
            return Decimal('0.00')
        agregado = self.notas_credito.filter(
            estado=self.ESTADO_AUTORIZADO,
        ).aggregate(total=Sum('importe_total'))
        total = agregado['total']
        if total is None:
            return Decimal('0.00')
        return Decimal(total).quantize(Decimal('0.01'))

    @property
    def saldo_disponible_nc(self) -> Decimal:
        """Saldo restante de la factura susceptible de devolución mediante Nota de Crédito."""
        if not self.es_factura:
            return Decimal('0.00')
        restante = (Decimal(self.importe_total or 0) - self.monto_acreditado).quantize(Decimal('0.01'))
        return restante if restante > Decimal('0.00') else Decimal('0.00')

    @property
    def puede_emitir_nota_credito(self) -> bool:
        return (
            self.es_factura
            and self.estado == self.ESTADO_AUTORIZADO
            and not self.es_comprador_consumidor_final
            and self.saldo_disponible_nc > Decimal('0.00')
        )

    def __str__(self):
        return f'{self.etiqueta_tipo} {self.numero_comprobante} - {self.emisor.ruc} ({self.estado})'


class DetalleComprobante(models.Model):
    comprobante = models.ForeignKey(Comprobante, on_delete=models.CASCADE, related_name='detalles')
    codigo_principal = models.CharField(max_length=25)
    descripcion = models.CharField(max_length=300)
    cantidad = models.DecimalField(max_digits=12, decimal_places=6)
    precio_unitario_sin_impuesto = models.DecimalField(max_digits=12, decimal_places=6)
    descuento = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    precio_total_sin_impuesto = models.DecimalField(max_digits=12, decimal_places=2)
    codigo_porcentaje_iva = models.CharField(max_length=4)
    tarifa_iva = models.DecimalField(max_digits=5, decimal_places=2)
    valor_iva = models.DecimalField(max_digits=12, decimal_places=2)

    def __str__(self):
        return f'{self.descripcion} x{self.cantidad}'
