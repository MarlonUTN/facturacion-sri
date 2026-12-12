from decimal import Decimal
from django.db import models

from comprobantes.services.calculos import CATALOGO_TARIFAS_IVA
from emisores.models import Emisor


class Cliente(models.Model):
    TIPO_RUC = '04'
    TIPO_CEDULA = '05'
    TIPO_PASAPORTE = '06'
    TIPO_EXTERIOR = '08'

    TIPO_IDENTIFICACION_CHOICES = [
        (TIPO_RUC, 'RUC (13 dígitos)'),
        (TIPO_CEDULA, 'Cédula (10 dígitos)'),
        (TIPO_PASAPORTE, 'Pasaporte'),
        (TIPO_EXTERIOR, 'Identificación del Exterior'),
    ]

    emisor = models.ForeignKey(
        Emisor,
        on_delete=models.CASCADE,
        related_name='clientes',
    )
    tipo_identificacion = models.CharField(
        max_length=2,
        choices=TIPO_IDENTIFICACION_CHOICES,
        default=TIPO_RUC,
    )
    identificacion = models.CharField(max_length=20)
    razon_social = models.CharField(max_length=300)
    email = models.EmailField(max_length=254, blank=True)
    direccion = models.CharField(max_length=300, blank=True)
    telefono = models.CharField(max_length=30, blank=True)
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['razon_social']
        constraints = [
            models.UniqueConstraint(
                fields=['emisor', 'identificacion'],
                name='unico_cliente_por_emisor_e_identificacion',
            )
        ]

    def __str__(self):
        return f'{self.razon_social} ({self.identificacion})'


class Producto(models.Model):
    IVA_15 = '4'
    IVA_0 = '0'
    IVA_5 = '5'
    IVA_8 = '8'
    IVA_NO_OBJETO = '6'
    IVA_EXENTO = '7'

    TARIFA_IVA_CHOICES = [
        (IVA_15, 'IVA 15%'),
        (IVA_0, 'IVA 0%'),
        (IVA_5, 'IVA 5%'),
        (IVA_8, 'IVA 8%'),
        (IVA_NO_OBJETO, 'No objeto de IVA (0%)'),
        (IVA_EXENTO, 'Exento de IVA (0%)'),
    ]

    emisor = models.ForeignKey(
        Emisor,
        on_delete=models.CASCADE,
        related_name='productos',
    )
    codigo = models.CharField(max_length=25)
    descripcion = models.CharField(max_length=300)
    precio_unitario = models.DecimalField(max_digits=12, decimal_places=6)
    codigo_porcentaje_iva = models.CharField(
        max_length=4,
        choices=TARIFA_IVA_CHOICES,
        default=IVA_15,
    )
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['descripcion']
        constraints = [
            models.UniqueConstraint(
                fields=['emisor', 'codigo'],
                name='unico_producto_por_emisor_y_codigo',
            )
        ]

    @property
    def tarifa_porcentaje(self) -> Decimal:
        return CATALOGO_TARIFAS_IVA.get(self.codigo_porcentaje_iva, Decimal('0.00'))

    @property
    def precio_con_iva(self) -> Decimal:
        factor = Decimal('1') + (self.tarifa_porcentaje / Decimal('100'))
        return (self.precio_unitario * factor).quantize(Decimal('0.01'))

    def __str__(self):
        return f'[{self.codigo}] {self.descripcion}'
