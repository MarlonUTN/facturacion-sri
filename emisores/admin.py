from django.contrib import admin
from .models import Emisor, Establecimiento, PuntoEmision


class PuntoEmisionInline(admin.TabularInline):
    model = PuntoEmision
    extra = 0


@admin.register(Establecimiento)
class EstablecimientoAdmin(admin.ModelAdmin):
    list_display = ('emisor', 'codigo', 'nombre', 'direccion', 'activo')
    list_filter = ('activo', 'emisor')
    search_fields = ('codigo', 'nombre', 'direccion', 'emisor__ruc', 'emisor__razon_social')
    inlines = [PuntoEmisionInline]


@admin.register(PuntoEmision)
class PuntoEmisionAdmin(admin.ModelAdmin):
    list_display = (
        'establecimiento', 'codigo', 'descripcion',
        'secuencial_siguiente', 'secuencial_nota_credito_siguiente',
        'es_principal', 'activo',
    )
    list_filter = ('es_principal', 'activo')
    search_fields = ('codigo', 'descripcion', 'establecimiento__emisor__ruc')


@admin.register(Emisor)
class EmisorAdmin(admin.ModelAdmin):
    list_display = (
        'razon_social', 'ruc', 'usuario', 'regimen',
        'ambiente', 'activo', 'estado_certificado', 'secuencial_factura',
    )
    list_filter = ('ambiente', 'activo', 'regimen')
    search_fields = ('ruc', 'razon_social', 'nombre_comercial', 'usuario__username', 'usuario__email')
    readonly_fields = (
        'api_key', 'certificado_vencimiento', 'certificado_titular',
        'certificado_emisor_ca', 'creado_en', 'actualizado_en',
    )
