from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
import io
from unittest.mock import patch

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from comprobantes.models import Comprobante
from comprobantes.services.email_service import enviar_correo_comprobante
from comprobantes.services.emision import EmisionError, emitir_comprobante
from comprobantes.services.ride_generator import generar_ride
from emisores.models import Emisor, Establecimiento, PuntoEmision
from emisores.services import CertificadoInvalidoError, LogoInvalidoError

User = get_user_model()
TEST_FERNET_KEY = Fernet.generate_key().decode()


def generar_p12_prueba(
    password: str = 'ClaveFirma2026!',
    cn_titular: str = 'MARLON DESARROLLADOR',
    cn_ca: str = 'AUTORIDAD CERTIFICADORA PRUEBAS EC',
    dias_inicio: int = -10,
    dias_vencimiento: int = 365,
) -> bytes:
    clave_privada = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ahora = datetime.now(dt_timezone.utc)

    subject = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, 'EC'),
        x509.NameAttribute(NameOID.COMMON_NAME, cn_titular),
    ])
    issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, 'EC'),
        x509.NameAttribute(NameOID.COMMON_NAME, cn_ca),
    ])

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(clave_privada.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora + timedelta(days=dias_inicio))
        .not_valid_after(ahora + timedelta(days=dias_vencimiento))
        .sign(clave_privada, hashes.SHA256())
    )

    return pkcs12.serialize_key_and_certificates(
        name=b'firma-sri',
        key=clave_privada,
        cert=cert,
        cas=None,
        encryption_algorithm=serialization.BestAvailableEncryption(password.encode('utf-8')),
    )


@override_settings(
    FERNET_MASTER_KEY=TEST_FERNET_KEY,
    EMAIL_ASYNC_ENABLED=False,
    DEFAULT_FROM_EMAIL='Facturacion Plataforma <notificaciones@plataforma.ec>',
    DISTRIBUIDOR_RUC='1712345678001',
)
class Fase1MultiEmisorTests(TestCase):
    def setUp(self):
        self.p12_valido = generar_p12_prueba(password='MiClaveP12#')
        self.emisor = Emisor.objects.create(
            ruc='1790012345001',
            razon_social='SOLUCIONES TECNOLOGICAS MARLON S.A.S.',
            nombre_comercial='MARLON CLOUD POS',
            direccion_matriz='Av. 10 de Agosto y Colón, Quito',
            direccion_establecimiento='Av. 10 de Agosto y Colón, Quito',
            email_contacto='facturacion@marlonpos.ec',
            regimen=Emisor.REGIMEN_RIMPE_EMPRENDEDOR,
            ambiente=Emisor.AMBIENTE_PRUEBAS,
        )
        self.emisor.cargar_certificado_p12(self.p12_valido, 'MiClaveP12#')

    def test_validacion_cifrado_y_vigencia_certificado_p12(self):
        self.assertEqual(self.emisor.estado_certificado, Emisor.CERT_VIGENTE)
        self.assertEqual(self.emisor.certificado_titular, 'MARLON DESARROLLADOR')
        self.assertEqual(self.emisor.certificado_emisor_ca, 'AUTORIDAD CERTIFICADORA PRUEBAS EC')
        self.assertGreater(self.emisor.dias_restantes_certificado, 300)
        self.assertTrue(self.emisor.tiene_configuracion_fiscal_completa)

        # Clave incorrecta es rechazada sin alterar el certificado actual
        with self.assertRaises(CertificadoInvalidoError):
            self.emisor.cargar_certificado_p12(self.p12_valido, 'ClaveErronea')

        # Certificado ya vencido es rechazado al subir
        p12_vencido = generar_p12_prueba(
            password='abc',
            dias_inicio=-400,
            dias_vencimiento=-5,
        )
        with self.assertRaises(CertificadoInvalidoError):
            self.emisor.cargar_certificado_p12(p12_vencido, 'abc')

        # Certificado por vencer (<= 30 dias) activa alerta POR_VENCER pero permite facturar
        p12_por_vencer = generar_p12_prueba(
            password='abc',
            dias_inicio=-300,
            dias_vencimiento=12,
        )
        self.emisor.cargar_certificado_p12(p12_por_vencer, 'abc')
        self.assertEqual(self.emisor.estado_certificado, Emisor.CERT_POR_VENCER)
        self.assertTrue(self.emisor.tiene_certificado_vigente)

    def test_procesamiento_logo_pillow_y_renderizado_en_ride_pdf(self):
        img = Image.new('RGBA', (1600, 900), (30, 64, 175, 255))
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        bytes_originales = buf.getvalue()

        self.emisor.cargar_logo(bytes_originales)
        self.assertIsNotNone(self.emisor.logo_bytes)
        self.assertLessEqual(len(bytes(self.emisor.logo_bytes)), 150 * 1024)
        self.assertIn(self.emisor.logo_mime_type, ('image/png', 'image/jpeg'))

        with Image.open(io.BytesIO(bytes(self.emisor.logo_bytes))) as procesada:
            self.assertLessEqual(procesada.width, 600)
            self.assertLessEqual(procesada.height, 300)

        with self.assertRaises(LogoInvalidoError):
            self.emisor.cargar_logo(b'no-es-una-imagen')

    def test_endpoint_registro_emisor_cerrado_al_publico_y_permitido_a_superadmin(self):
        client = APIClient()
        payload = {
            'ruc': '0991234567001',
            'razon_social': 'INTRUSO S.A.',
            'direccion_matriz': 'Calle 1',
            'direccion_establecimiento': 'Calle 1',
        }
        resp_anon = client.post('/api/emisores/registro/', payload, format='json')
        self.assertIn(resp_anon.status_code, (401, 403))
        self.assertFalse(Emisor.objects.filter(ruc='0991234567001').exists())

        admin_user = User.objects.create_superuser('admin', 'admin@test.com', 'AdminPass123!')
        client.force_login(admin_user)
        resp_admin = client.post('/api/emisores/registro/', payload, format='json')
        self.assertEqual(resp_admin.status_code, 201)
        nuevo = Emisor.objects.get(ruc='0991234567001')
        self.assertEqual(nuevo.establecimientos.count(), 1)
        self.assertEqual(PuntoEmision.objects.filter(establecimiento__emisor=nuevo).count(), 1)

    @patch('comprobantes.services.emision.procesar_comprobante_completo')
    def test_emision_multi_punto_firma_xades_real_snapshot_y_correo_personalizado(self, mock_sri):
        mock_sri.return_value = {
            'estado_final': 'AUTORIZADO',
            'numero_autorizacion': '0812202601179001234500110020030000001001234567811',
            'fecha_autorizacion': '2026-12-08T19:50:00-05:00',
            'comprobante_autorizado': '',
            'mensajes': [],
        }

        # Cargar logo real
        img = Image.new('RGB', (400, 180), (15, 23, 42))
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        self.emisor.cargar_logo(buf.getvalue())

        # Crear segundo establecimiento y punto de emision con secuencial inicial 100
        estab_sucursal = Establecimiento.objects.create(
            emisor=self.emisor,
            codigo='002',
            nombre='Sucursal Norte',
            direccion='Av. Prensa N54-10, Quito',
        )
        punto_sucursal = PuntoEmision.objects.create(
            establecimiento=estab_sucursal,
            codigo='003',
            descripcion='Caja Suscripciones SaaS',
            secuencial_siguiente=100,
            es_principal=False,
        )

        payload = {
            'cliente': {
                'tipo_identificacion': '04',
                'identificacion': '0990011223001',
                'razon_social': 'CLIENTE SUSCRIPCION POS S.A.',
                'direccion': 'Av. Francisco de Orellana, Guayaquil',
                'email': 'pagos@clientepos.ec',
                'telefono': '0998887766',
            },
            'items': [
                {
                    'codigo': 'SAAS-MENSUAL',
                    'descripcion': 'Suscripción Mensual Sistema POS',
                    'cantidad': '1',
                    'precio_unitario_sin_impuesto': '25.00',
                    'codigo_porcentaje_iva': '4',  # 15%
                    'descuento': '5.00',
                },
                {
                    'codigo': 'CAP-01',
                    'descripcion': 'Capacitación exenta / 0%',
                    'cantidad': '1',
                    'precio_unitario_sin_impuesto': '10.00',
                    'codigo_porcentaje_iva': '0',  # 0%
                    'descuento': '0.00',
                },
            ],
            'pagos': [
                {
                    'forma_pago': '20',
                    'total': '33.00',  # (25 - 5)*1.15 + 10 = 23 + 10 = 33.00
                    'plazo': 15,
                    'unidad_tiempo': 'dias',
                }
            ],
        }

        resultado = emitir_comprobante(self.emisor, payload, punto_emision=punto_sucursal)
        self.assertEqual(resultado['estado'], Comprobante.ESTADO_AUTORIZADO)
        self.assertEqual(resultado['secuencial'], '000000100')
        self.assertEqual( resultado['importe_total'], '33.00')
        self.assertTrue(resultado['email_sent'])

        punto_sucursal.refresh_from_db()
        self.assertEqual(punto_sucursal.secuencial_siguiente, 101)

        comp = Comprobante.objects.get(pk=resultado['id'])
        self.assertEqual(comp.numero_comprobante, '002-003-000000100')
        self.assertIn('<ds:Signature', comp.xml_firmado)
        self.assertIn('<estab>002</estab>', comp.xml_generado)
        self.assertIn('<ptoEmi>003</ptoEmi>', comp.xml_generado)
        self.assertIn('<totalDescuento>5.00</totalDescuento>', comp.xml_generado)
        self.assertIn('<plazo>15</plazo>', comp.xml_generado)
        self.assertIn('CONTRIBUYENTE RÉGIMEN RIMPE', comp.xml_generado)

        # Inmutabilidad snapshot: aunque cambie el emisor, el comprobante mantiene 002-003
        self.emisor.codigo_establecimiento = '009'
        self.emisor.codigo_punto_emision = '009'
        self.emisor.save()
        comp.refresh_from_db()
        self.assertEqual(comp.numero_comprobante, '002-003-000000100')

        # RIDE PDF valido con logo incrustado
        pdf_bytes = generar_ride(self.emisor, comp, comp.detalles.all())
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))

        # Correo saliente lleva Nombre Comercial en From y email_contacto en Reply-To
        self.assertEqual(len(mail.outbox), 1)
        correo = mail.outbox[0]
        self.assertIn('MARLON CLOUD POS', correo.from_email)
        self.assertIn('notificaciones@plataforma.ec', correo.from_email)
        self.assertEqual(correo.reply_to, ['facturacion@marlonpos.ec'])
        self.assertIn('002-003-000000100', correo.subject)

    def test_continuidad_secuencial_emisor_existente_pos_y_bloqueo_suspension(self):
        # Simula el Emisor actual del POS en produccion que ya iba por la factura 45
        emisor_pos = Emisor.objects.create(
            ruc='1710020030001',
            razon_social='NEGOCIO POS ACTUAL',
            direccion_matriz='Quito Centro',
            direccion_establecimiento='Quito Centro',
            secuencial_factura=45,
        )
        emisor_pos.cargar_certificado_p12(self.p12_valido, 'MiClaveP12#')

        punto = emisor_pos.obtener_o_crear_punto_emision_principal()
        self.assertEqual(punto.secuencial_siguiente, 46)
        self.assertEqual(emisor_pos.siguiente_secuencial_factura(), 46)
        self.assertEqual(emisor_pos.secuencial_factura, 46)

        # Si el Superadmin suspende al emisor, ni la API ni el motor permiten emitir
        emisor_pos.activo = False
        emisor_pos.save()

        client_pos = APIClient()
        client_pos.credentials(HTTP_AUTHORIZATION=f'ApiKey {emisor_pos.api_key}')
        resp = client_pos.post('/api/comprobantes/emitir/', {'items': [], 'pagos': []}, format='json')
        self.assertEqual(resp.status_code, 401)

        with self.assertRaises(EmisionError) as ctx:
            emitir_comprobante(emisor_pos, {'items': [], 'pagos': []})
        self.assertEqual(ctx.exception.codigo, 'emisor_suspendido')
