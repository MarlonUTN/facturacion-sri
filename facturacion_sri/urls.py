from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path


def health_check(request):
    return JsonResponse({'status': 'ok'})


urlpatterns = [
    path('admin/', admin.site.urls),
    path('health/', health_check, name='health-check'),
    # API REST para integracion con POS (contrato intacto)
    path('api/emisores/', include('emisores.urls')),
    path('api/comprobantes/', include('comprobantes.urls')),
    # Interfaz Web Multi-RUC (Superadmin + Portal del Facturador)
    path('', include('portal.urls')),
]
