from rest_framework import generics, permissions, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Emisor
from .serializers import (
    EmisorPerfilSerializer,
    EmisorRegistroSerializer,
    SubirCertificadoSerializer,
)
from .services import CertificadoInvalidoError


class RegistroEmisorView(generics.CreateAPIView):
    """
    POST /api/emisores/registro/
    Restringido exclusivamente a usuarios Superadmin (is_staff / is_superuser).
    """
    queryset = Emisor.objects.all()
    serializer_class = EmisorRegistroSerializer
    authentication_classes = [SessionAuthentication]
    permission_classes = [permissions.IsAdminUser]

    def perform_create(self, serializer):
        emisor = serializer.save()
        emisor.obtener_o_crear_punto_emision_principal()


class MiPerfilEmisorView(APIView):
    """GET /api/emisores/mi-perfil/ -> datos del emisor autenticado por API Key."""

    def get(self, request):
        serializer = EmisorPerfilSerializer(request.user)
        return Response(serializer.data)


class SubirCertificadoView(APIView):
    """
    POST /api/emisores/certificado/   (multipart/form-data)
    Campos: archivo_p12, password

    Valida que el .p12 se abra con la contrasena, verifica su vigencia,
    extrae fecha de expiracion y titular, y guarda todo cifrado con Fernet.
    """
    parser_classes = [MultiPartParser]

    def post(self, request):
        serializer = SubirCertificadoSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        archivo = serializer.validated_data['archivo_p12']
        password = serializer.validated_data['password']
        contenido = archivo.read()

        emisor = request.user
        try:
            meta = emisor.cargar_certificado_p12(contenido, password)
        except CertificadoInvalidoError as exc:
            return Response(
                {'detail': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'detail': 'Certificado cargado y validado correctamente.',
                'titular': meta['titular'],
                'entidad_emisora': meta['entidad_emisora'],
                'fecha_vencimiento': meta['fecha_vencimiento'].isoformat(),
            }
        )
