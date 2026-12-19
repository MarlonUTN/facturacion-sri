from django.urls import path
from .views import (
    DetalleComprobanteAPIView,
    EmitirComprobanteView,
    EmitirNotaCreditoView,
    RideComprobanteView,
    ReenviarCorreoComprobanteView,
)

urlpatterns = [
    path('emitir/', EmitirComprobanteView.as_view(), name='comprobante-emitir'),
    path('notas-credito/emitir/', EmitirNotaCreditoView.as_view(), name='nota-credito-emitir'),
    path('<int:comprobante_id>/', DetalleComprobanteAPIView.as_view(), name='comprobante-detalle'),
    path('<int:comprobante_id>/nota-credito/', EmitirNotaCreditoView.as_view(), name='comprobante-emitir-nota-credito'),
    path('<int:comprobante_id>/ride/', RideComprobanteView.as_view(), name='comprobante-ride'),
    path('<int:comprobante_id>/reenviar-correo/', ReenviarCorreoComprobanteView.as_view(), name='comprobante-reenviar-correo'),
]
