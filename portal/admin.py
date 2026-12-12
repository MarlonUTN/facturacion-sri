from django.contrib import admin
from .models import Cliente, Producto


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    list_display = ('razon_social', 'tipo_identificacion', 'identificacion', 'email', 'emisor', 'activo')
    list_filter = ('tipo_identificacion', 'activo', 'emisor')
    search_fields = ('identificacion', 'razon_social', 'email', 'emisor__ruc')


@admin.register(Producto)
class ProductoAdmin(admin.ModelAdmin):
    list_display = ('codigo', 'descripcion', 'precio_unitario', 'codigo_porcentaje_iva', 'emisor', 'activo')
    list_filter = ('codigo_porcentaje_iva', 'activo', 'emisor')
    search_fields = ('codigo', 'descripcion', 'emisor__ruc')
