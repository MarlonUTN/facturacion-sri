import secrets
from datetime import timedelta

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models, transaction
from django.utils import timezone

from core.crypto import cifrar_bytes, cifrar_texto
from emisores.services import procesar_logo_emisor, validar_y_extraer_p12

validador_codigo_tres_digitos = RegexValidator(
    regex=r'^\d{3}$',
    message='El código debe tener exactamente 3 dígitos numéricos (ej. 001).',
)

validador_ruc_trece_digitos = RegexValidator(
    regex=r'^\d{13}$',
    message='El RUC debe tener exactamente 13 dígitos numéricos.',
)


class Emisor(models.Model):
    AMBIENTE_PRUEBAS = '1'
    AMBIENTE_PRODUCCION = '2'
    AMBIENTE_CHOICES = [
        (AMBIENTE_PRUEBAS, 'Pruebas'),
        (AMBIENTE_PRODUCCION, 'Producción'),
    ]

    REGIMEN_GENERAL = 'GENERAL'
    REGIMEN_RIMPE_EMPRENDEDOR = 'RIMPE_EMPRENDEDOR'
    REGIMEN_RIMPE_NEGOCIO_POPULAR = 'RIMPE_NEGOCIO_POPULAR'
    REGIMEN_CHOICES = [
        (REGIMEN_GENERAL, 'Régimen General'),
        (REGIMEN_RIMPE_EMPRENDEDOR, 'RIMPE - Emprendedor'),
        (REGIMEN_RIMPE_NEGOCIO_POPULAR, 'RIMPE - Negocio Popular'),
    ]

    CERT_SIN_SUBIR = 'SIN_SUBIR'
    CERT_VIGENTE = 'VIGENTE'
    CERT_POR_VENCER = 'POR_VENCER'
    CERT_VENCIDO = 'VENCIDO'
    DIAS_ALERTA_CERTIFICADO = 30

    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='emisor',
    )

    ruc = models.CharField(
        max_length=13,
        unique=True,
        validators=[validador_ruc_trece_digitos],
    )
    razon_social = models.CharField(max_length=300, blank=True)
    nombre_comercial = models.CharField(max_length=300, blank=True)
    direccion_matriz = models.CharField(max_length=300, blank=True)
    direccion_establecimiento = models.CharField(max_length=300, blank=True)
    codigo_establecimiento = models.CharField(
        max_length=3,
        default='001',
        validators=[validador_codigo_tres_digitos],
    )
    codigo_punto_emision = models.CharField(
        max_length=3,
        default='001',
        validators=[validador_codigo_tres_digitos],
    )
    email_contacto = models.EmailField(max_length=254, blank=True, default='', db_default='')
    telefono = models.CharField(max_length=30, blank=True, default='', db_default='')

    obligado_contabilidad = models.BooleanField(default=False)
    contribuyente_especial = models.CharField(max_length=20, blank=True)
    regimen = models.CharField(
        max_length=30,
        choices=REGIMEN_CHOICES,
        default=REGIMEN_GENERAL,
        db_default=REGIMEN_GENERAL,
    )
    es_rimpe_emprendedor = models.BooleanField(default=False)
    ambiente = models.CharField(
        max_length=1,
        choices=AMBIENTE_CHOICES,
        default=AMBIENTE_PRUEBAS,
    )

    certificado_p12 = models.BinaryField(null=True, blank=True)
    certificado_password_cifrada = models.CharField(max_length=500, blank=True)
    certificado_vencimiento = models.DateTimeField(null=True, blank=True)
    certificado_titular = models.CharField(max_length=300, blank=True, default='', db_default='')
    certificado_emisor_ca = models.CharField(max_length=300, blank=True, default='', db_default='')

    logo_bytes = models.BinaryField(null=True, blank=True)
    logo_mime_type = models.CharField(max_length=50, blank=True, default='', db_default='')

    secuencial_factura = models.PositiveIntegerField(default=1)
    api_key = models.CharField(max_length=64, unique=True, editable=False)
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.api_key:
            self.api_key = secrets.token_hex(32)

        # Compatibilidad bidireccional entre el campo legacy booleano y regimen
        if (
            self._state.adding
            and self.es_rimpe_emprendedor
            and self.regimen == self.REGIMEN_GENERAL
        ):
            self.regimen = self.REGIMEN_RIMPE_EMPRENDEDOR
        else:
            self.es_rimpe_emprendedor = (
                self.regimen == self.REGIMEN_RIMPE_EMPRENDEDOR
            )

        if not self.direccion_establecimiento and self.direccion_matriz:
            self.direccion_establecimiento = self.direccion_matriz

        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            campos_set = set(update_fields)
            if 'regimen' in campos_set or 'es_rimpe_emprendedor' in campos_set:
                campos_set.update({'regimen', 'es_rimpe_emprendedor'})
            kwargs['update_fields'] = list(campos_set)

        super().save(*args, **kwargs)

    def __str__(self):
        nombre = self.razon_social or 'Sin Razón Social'
        return f'{nombre} ({self.ruc})'

    @property
    def leyenda_regimen(self) -> str:
        if self.regimen == self.REGIMEN_RIMPE_EMPRENDEDOR or self.es_rimpe_emprendedor:
            return 'CONTRIBUYENTE RÉGIMEN RIMPE'
        if self.regimen == self.REGIMEN_RIMPE_NEGOCIO_POPULAR:
            return 'CONTRIBUYENTE NEGOCIO POPULAR - RÉGIMEN RIMPE'
        return ''

    @property
    def dias_restantes_certificado(self) -> int | None:
        if not self.certificado_p12 or not self.certificado_vencimiento:
            return None
        delta = self.certificado_vencimiento - timezone.now()
        return delta.days

    @property
    def estado_certificado(self) -> str:
        if not self.certificado_p12:
            return self.CERT_SIN_SUBIR
        if not self.certificado_vencimiento:
            return self.CERT_VIGENTE
        ahora = timezone.now()
        if self.certificado_vencimiento <= ahora:
            return self.CERT_VENCIDO
        if self.certificado_vencimiento <= ahora + timedelta(days=self.DIAS_ALERTA_CERTIFICADO):
            return self.CERT_POR_VENCER
        return self.CERT_VIGENTE

    @property
    def tiene_certificado_vigente(self) -> bool:
        return self.estado_certificado in (self.CERT_VIGENTE, self.CERT_POR_VENCER)

    def requisitos_pendientes_emision(self) -> list[str]:
        """Devuelve la lista legible de pasos faltantes para poder facturar."""
        pendientes = []
        if not self.activo:
            pendientes.append('La cuenta del emisor está suspendida.')
        if not (self.razon_social or '').strip():
            pendientes.append('Falta registrar la Razón Social.')
        if not (self.direccion_matriz or '').strip():
            pendientes.append('Falta registrar la Dirección Matriz.')
        if self.estado_certificado == self.CERT_SIN_SUBIR:
            pendientes.append('Falta cargar el certificado de firma electrónica (.p12).')
        elif self.estado_certificado == self.CERT_VENCIDO:
            pendientes.append('El certificado de firma electrónica (.p12) está vencido.')
        return pendientes

    @property
    def tiene_configuracion_fiscal_completa(self) -> bool:
        return len(self.requisitos_pendientes_emision()) == 0

    def cargar_certificado_p12(
        self,
        p12_bytes: bytes,
        password: str,
        *,
        permitir_vencido: bool = False,
    ) -> dict:
        meta = validar_y_extraer_p12(
            p12_bytes,
            password,
            permitir_vencido=permitir_vencido,
        )
        self.certificado_p12 = cifrar_bytes(p12_bytes)
        self.certificado_password_cifrada = cifrar_texto(password)
        self.certificado_vencimiento = meta['fecha_vencimiento']
        self.certificado_titular = meta['titular']
        self.certificado_emisor_ca = meta['entidad_emisora']
        self.save(
            update_fields=[
                'certificado_p12',
                'certificado_password_cifrada',
                'certificado_vencimiento',
                'certificado_titular',
                'certificado_emisor_ca',
                'actualizado_en',
            ]
        )
        return meta

    def cargar_logo(self, archivo_bytes: bytes) -> None:
        logo_optimizado, mime_type = procesar_logo_emisor(archivo_bytes)
        self.logo_bytes = logo_optimizado
        self.logo_mime_type = mime_type
        self.save(update_fields=['logo_bytes', 'logo_mime_type', 'actualizado_en'])

    def obtener_o_crear_punto_emision_principal(self):
        punto = (
            PuntoEmision.objects.select_related('establecimiento')
            .filter(
                establecimiento__emisor=self,
                establecimiento__activo=True,
                activo=True,
            )
            .order_by('-es_principal', 'establecimiento__codigo', 'codigo')
            .first()
        )
        if punto is not None:
            return punto

        cod_estab = (self.codigo_establecimiento or '001').zfill(3)[:3]
        cod_pto = (self.codigo_punto_emision or '001').zfill(3)[:3]
        dir_estab = (
            self.direccion_establecimiento
            or self.direccion_matriz
            or 'Dirección Matriz'
        )

        estab, _ = Establecimiento.objects.get_or_create(
            emisor=self,
            codigo=cod_estab,
            defaults={
                'nombre': self.nombre_comercial or 'Matriz',
                'direccion': dir_estab,
                'activo': True,
            },
        )

        max_emitido = max(
            (
                int(sec)
                for sec in self.comprobantes.filter(tipo_comprobante='01').values_list('secuencial', flat=True)
                if sec and sec.isdigit()
            ),
            default=0,
        )
        if max_emitido > 0 or self.secuencial_factura > 1:
            secuencial_inicial = max(self.secuencial_factura, max_emitido) + 1
        else:
            secuencial_inicial = 1

        punto, _ = PuntoEmision.objects.get_or_create(
            establecimiento=estab,
            codigo=cod_pto,
            defaults={
                'descripcion': 'Punto de emisión principal',
                'secuencial_siguiente': secuencial_inicial,
                'es_principal': True,
                'activo': True,
            },
        )
        return punto

    def siguiente_secuencial_factura(self) -> int:
        punto = self.obtener_o_crear_punto_emision_principal()
        secuencial = punto.tomar_siguiente_secuencial()
        self.secuencial_factura = secuencial
        return secuencial

    # Compatibilidad con EmisorAPIKeyAuthentication en DRF
    @property
    def is_authenticated(self):
        return True

    @property
    def is_anonymous(self):
        return False

    @property
    def is_active(self):
        return self.activo


class Establecimiento(models.Model):
    emisor = models.ForeignKey(
        Emisor,
        on_delete=models.CASCADE,
        related_name='establecimientos',
    )
    codigo = models.CharField(
        max_length=3,
        default='001',
        validators=[validador_codigo_tres_digitos],
    )
    nombre = models.CharField(max_length=200, blank=True, default='Matriz')
    direccion = models.CharField(max_length=300)
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['codigo']
        constraints = [
            models.UniqueConstraint(
                fields=['emisor', 'codigo'],
                name='unico_establecimiento_por_emisor',
            ),
        ]

    def __str__(self):
        return f'{self.emisor.ruc} - Estab. {self.codigo} ({self.nombre or self.direccion})'


class PuntoEmision(models.Model):
    establecimiento = models.ForeignKey(
        Establecimiento,
        on_delete=models.CASCADE,
        related_name='puntos_emision',
    )
    codigo = models.CharField(
        max_length=3,
        default='001',
        validators=[validador_codigo_tres_digitos],
    )
    descripcion = models.CharField(max_length=200, blank=True, default='Caja Principal')
    secuencial_siguiente = models.PositiveIntegerField(default=1)
    secuencial_nota_credito_siguiente = models.PositiveIntegerField(default=1, db_default=1)
    es_principal = models.BooleanField(default=False)
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-es_principal', 'establecimiento__codigo', 'codigo']
        constraints = [
            models.UniqueConstraint(
                fields=['establecimiento', 'codigo'],
                name='unico_punto_por_establecimiento',
            ),
        ]

    def __str__(self):
        return f'{self.establecimiento.codigo}-{self.codigo} (próx: {str(self.secuencial_siguiente).zfill(9)})'

    @property
    def serie(self) -> str:
        return f'{self.establecimiento.codigo}-{self.codigo}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.es_principal:
            # Asegura un unico punto principal por Emisor y sincroniza campos legacy
            PuntoEmision.objects.filter(
                establecimiento__emisor_id=self.establecimiento.emisor_id,
                es_principal=True,
            ).exclude(pk=self.pk).update(es_principal=False)

            Emisor.objects.filter(pk=self.establecimiento.emisor_id).update(
                codigo_establecimiento=self.establecimiento.codigo,
                direccion_establecimiento=self.establecimiento.direccion,
                codigo_punto_emision=self.codigo,
            )

    def tomar_siguiente_secuencial(self) -> int:
        """
        Reserva atomicamente el secuencial actual de factura y deja preparado
        el siguiente (+1) usando bloqueo de fila (SELECT ... FOR UPDATE).
        """
        with transaction.atomic():
            punto = (
                PuntoEmision.objects.select_for_update()
                .select_related('establecimiento')
                .get(pk=self.pk)
            )
            actual = punto.secuencial_siguiente
            if punto.es_principal:
                emisor_sec = (
                    Emisor.objects.select_for_update()
                    .filter(pk=punto.establecimiento.emisor_id)
                    .values_list('secuencial_factura', flat=True)
                    .first()
                    or 0
                )
                # Auto-ajuste seguro si durante un rolling deploy el contenedor anterior
                # o un cambio en Admin avanzo secuencial_factura por encima de lo previsto
                from django.apps import apps
                ComprobanteModel = apps.get_model('comprobantes', 'Comprobante')
                tiene_previos = (
                    emisor_sec > 1
                    or ComprobanteModel.objects.filter(
                        emisor_id=punto.establecimiento.emisor_id,
                        tipo_comprobante='01',
                    ).exists()
                )
                if tiene_previos and emisor_sec >= actual:
                    actual = emisor_sec + 1

            punto.secuencial_siguiente = actual + 1
            PuntoEmision.objects.filter(pk=punto.pk).update(
                secuencial_siguiente=punto.secuencial_siguiente,
                actualizado_en=timezone.now(),
            )
            if punto.es_principal:
                Emisor.objects.filter(pk=punto.establecimiento.emisor_id).update(
                    secuencial_factura=actual,
                )
            self.secuencial_siguiente = punto.secuencial_siguiente
            return actual

    def tomar_siguiente_secuencial_nota_credito(self) -> int:
        """
        Reserva atomicamente el secuencial actual de Nota de Crédito (codDoc='04')
        y deja preparado el siguiente (+1) usando bloqueo de fila (SELECT ... FOR UPDATE).
        """
        with transaction.atomic():
            punto = (
                PuntoEmision.objects.select_for_update()
                .select_related('establecimiento')
                .get(pk=self.pk)
            )
            actual = punto.secuencial_nota_credito_siguiente

            from django.apps import apps
            ComprobanteModel = apps.get_model('comprobantes', 'Comprobante')
            existentes_nc = ComprobanteModel.objects.filter(
                emisor_id=punto.establecimiento.emisor_id,
                tipo_comprobante='04',
                codigo_establecimiento=punto.establecimiento.codigo,
                codigo_punto_emision=punto.codigo,
            ).values_list('secuencial', flat=True)
            max_nc = max(
                (int(s) for s in existentes_nc if s and s.isdigit()),
                default=0,
            )
            if max_nc >= actual:
                actual = max_nc + 1

            punto.secuencial_nota_credito_siguiente = actual + 1
            PuntoEmision.objects.filter(pk=punto.pk).update(
                secuencial_nota_credito_siguiente=punto.secuencial_nota_credito_siguiente,
                actualizado_en=timezone.now(),
            )
            self.secuencial_nota_credito_siguiente = punto.secuencial_nota_credito_siguiente
            return actual
