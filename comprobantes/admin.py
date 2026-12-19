from django.contrib import admin
from .models import Comprobante, DetalleComprobante


class DetalleComprobanteInline(admin.TabularInline):
    model = DetalleComprobante
    extra = 0
    readonly_fields = (
        'codigo_principal', 'descripcion', 'cantidad',
        'precio_unitario_sin_impuesto', 'descuento',
        'precio_total_sin_impuesto', 'tarifa_iva', 'valor_iva',
    )


@admin.register(Comprobante)
class ComprobanteAdmin(admin.ModelAdmin):
    list_display = (
        'tipo_comprobante', 'numero_comprobante', 'emisor', 'razon_social_comprador',
        'email_comprador', 'importe_total', 'estado',
        'email_sent', 'email_sent_at', 'creado_en',
    )
    list_filter = ('tipo_comprobante', 'estado', 'email_sent', 'emisor')
    search_fields = (
        'secuencial', 'clave_acceso', 'numero_autorizacion',
        'identificacion_comprador', 'razon_social_comprador', 'email_comprador',
    )
    readonly_fields = (
        'clave_acceso', 'numero_autorizacion', 'fecha_autorizacion',
        'email_sent', 'email_sent_at', 'email_error',
        'creado_en', 'actualizado_en',
    )
    inlines = [DetalleComprobanteInline]
