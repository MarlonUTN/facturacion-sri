from django.urls import path

from .views_auth import (
    CambiarPasswordView,
    CuentaSuspendidaView,
    PortalLoginView,
    PortalLogoutView,
    RaizRedirectView,
)
from .views_catalogos import (
    ClienteEditarView,
    ClienteEliminarView,
    ClienteListCreateView,
    ProductoEditarView,
    ProductoEliminarView,
    ProductoListCreateView,
)
from .views_facturacion import (
    ComprobanteDetalleView,
    ComprobanteListView,
    DescargarRidePortalView,
    DescargarXmlPortalView,
    NuevaFacturaManualView,
    NuevaNotaCreditoManualView,
    ReenviarCorreoPortalView,
    ReintentarSriPortalView,
)
from .views_portal import (
    ConfiguracionFiscalView,
    GuardarEstablecimientoView,
    GuardarPuntoEmisionView,
    LogoEmisorView,
    PortalDashboardView,
    SubirCertificadoPortalView,
)
from .views_superadmin import (
    SuperadminCrearEmisorView,
    SuperadminDashboardView,
    SuperadminEditarEmisorView,
    SuperadminToggleEstadoEmisorView,
)

app_name = 'portal'

urlpatterns = [
    # Entrada raiz y autenticacion
    path('', RaizRedirectView.as_view(), name='raiz'),
    path('login/', PortalLoginView.as_view(), name='login'),
    path('logout/', PortalLogoutView.as_view(), name='logout'),
    path('cuenta/password/', CambiarPasswordView.as_view(), name='cambiar_password'),

    # Area 1: Panel Superadmin (solo is_superuser)
    path('panel/', SuperadminDashboardView.as_view(), name='superadmin_dashboard'),
    path('panel/emisores/nuevo/', SuperadminCrearEmisorView.as_view(), name='superadmin_crear_emisor'),
    path('panel/emisores/<int:emisor_id>/editar/', SuperadminEditarEmisorView.as_view(), name='superadmin_editar_emisor'),
    path('panel/emisores/<int:emisor_id>/toggle-estado/', SuperadminToggleEstadoEmisorView.as_view(), name='superadmin_toggle_emisor'),

    # Area 2: Portal del Facturador (aislado por Emisor/RUC)
    path('portal/', PortalDashboardView.as_view(), name='dashboard'),
    path('portal/suspendido/', CuentaSuspendidaView.as_view(), name='cuenta_suspendida'),
    path('portal/logo/', LogoEmisorView.as_view(), name='mi_logo'),

    # Configuracion Fiscal y Firma .p12
    path('portal/configuracion/', ConfiguracionFiscalView.as_view(), name='configuracion'),
    path('portal/configuracion/certificado/', SubirCertificadoPortalView.as_view(), name='subir_certificado'),
    path('portal/configuracion/establecimientos/guardar/', GuardarEstablecimientoView.as_view(), name='crear_establecimiento'),
    path('portal/configuracion/establecimientos/<int:estab_id>/editar/', GuardarEstablecimientoView.as_view(), name='editar_establecimiento'),
    path('portal/configuracion/puntos/guardar/', GuardarPuntoEmisionView.as_view(), name='crear_punto_emision'),
    path('portal/configuracion/puntos/<int:punto_id>/editar/', GuardarPuntoEmisionView.as_view(), name='editar_punto_emision'),

    # Catalogo de Clientes
    path('portal/clientes/', ClienteListCreateView.as_view(), name='clientes_lista'),
    path('portal/clientes/<int:cliente_id>/editar/', ClienteEditarView.as_view(), name='cliente_editar'),
    path('portal/clientes/<int:cliente_id>/eliminar/', ClienteEliminarView.as_view(), name='cliente_eliminar'),

    # Catalogo de Productos y Servicios
    path('portal/productos/', ProductoListCreateView.as_view(), name='productos_lista'),
    path('portal/productos/<int:producto_id>/editar/', ProductoEditarView.as_view(), name='producto_editar'),
    path('portal/productos/<int:producto_id>/eliminar/', ProductoEliminarView.as_view(), name='producto_eliminar'),

    # Emision Manual e Historial de Comprobantes
    path('portal/facturas/nueva/', NuevaFacturaManualView.as_view(), name='nueva_factura'),
    path('portal/notas-credito/nueva/', NuevaNotaCreditoManualView.as_view(), name='nueva_nota_credito'),
    path('portal/comprobantes/', ComprobanteListView.as_view(), name='comprobantes_lista'),
    path('portal/comprobantes/<int:comprobante_id>/', ComprobanteDetalleView.as_view(), name='comprobante_detalle'),
    path('portal/comprobantes/<int:comprobante_id>/ride/', DescargarRidePortalView.as_view(), name='comprobante_ride'),
    path('portal/comprobantes/<int:comprobante_id>/xml/', DescargarXmlPortalView.as_view(), name='comprobante_xml'),
    path('portal/comprobantes/<int:comprobante_id>/reenviar-correo/', ReenviarCorreoPortalView.as_view(), name='comprobante_reenviar_correo'),
    path('portal/comprobantes/<int:comprobante_id>/reintentar-sri/', ReintentarSriPortalView.as_view(), name='comprobante_reintentar_sri'),
]
