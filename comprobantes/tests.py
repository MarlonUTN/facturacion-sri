import io
import smtplib
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from comprobantes.models import Comprobante, DetalleComprobante
from comprobantes.services.email_service import (
    encolar_envio_correo_factura,
    enviar_correo_comprobante,
)
from emisores.models import Emisor


class EmailComprobanteTests(TestCase):
    def setUp(self):
        self.emisor = Emisor.objects.create(
            ruc='1790012345001',
            razon_social='COMERCIAL DEMO S.A.',
            nombre_comercial='TIENDA DEMO',
            direccion_matriz='Av. Amazonas N34-123',
            direccion_establecimiento='Av. Amazonas N34-123',
            codigo_establecimiento='001',
            codigo_punto_emision='002',
            obligado_contabilidad=True,
            ambiente=Emisor.AMBIENTE_PRUEBAS,
            certificado_p12=b'certificado-cifrado-mock',
            certificado_password_cifrada='pass-cifrada-mock',
        )
        self.client_api = APIClient()
        self.client_api.credentials(HTTP_AUTHORIZATION=f'ApiKey {self.emisor.api_key}')

    def _crear_comprobante_autorizado(
        self,
        *,
        secuencial='000000015',
        tipo_id='05',
        identificacion='1710034065',
        razon_social='Juan Pérez',
        email='juan.perez@correo.com',
        telefono='0991234567',
        estado=Comprobante.ESTADO_AUTORIZADO,
    ) -> Comprobante:
        secuencial_limpio = str(secuencial).zfill(9)
        clave = f'031220260117900123450011001002{secuencial_limpio}1234567813'
        comp = Comprobante.objects.create(
            emisor=self.emisor,
            secuencial=secuencial_limpio,
            clave_acceso=clave,
            tipo_identificacion_comprador=tipo_id,
            identificacion_comprador=identificacion,
            razon_social_comprador=razon_social,
            direccion_comprador='Calle Principal 123',
            email_comprador=email,
            telefono_comprador=telefono,
            total_sin_impuestos=Decimal('2.00'),
            total_iva=Decimal('0.30'),
            importe_total=Decimal('2.30'),
            payload_original={'pagos': [{'forma_pago': 'efectivo', 'total': '2.30'}]},
            estado=estado,
            xml_firmado='<factura id="comprobante" version="1.1.0"><infoTributaria/></factura>',
            numero_autorizacion=clave if estado == Comprobante.ESTADO_AUTORIZADO else '',
            fecha_autorizacion=timezone.now() if estado == Comprobante.ESTADO_AUTORIZADO else None,
        )
        DetalleComprobante.objects.create(
            comprobante=comp,
            codigo_principal='78610001',
            descripcion='Producto de prueba',
            cantidad=Decimal('2.000000'),
            precio_unitario_sin_impuesto=Decimal('1.000000'),
            descuento=Decimal('0.00'),
            precio_total_sin_impuesto=Decimal('2.00'),
            codigo_porcentaje_iva='4',
            tarifa_iva=Decimal('15.00'),
            valor_iva=Decimal('0.30'),
        )
        return comp

    def test_envio_exitoso_construye_html_texto_y_adjuntos_pdf_xml(self):
        comp = self._crear_comprobante_autorizado()

        resultado = enviar_correo_comprobante(comp)

        self.assertTrue(resultado['enviado'])
        self.assertEqual(len(mail.outbox), 1)

        mensaje = mail.outbox[0]
        self.assertEqual(mensaje.to, ['juan.perez@correo.com'])
        self.assertIn('001-002-000000015', mensaje.subject)
        self.assertIn('TIENDA DEMO', mensaje.subject)
        self.assertIn(comp.clave_acceso, mensaje.body)
        self.assertIn('2.30', mensaje.body)

        # Verifica alternativa HTML
        self.assertEqual(len(mensaje.alternatives), 1)
        contenido_html, mimetype_html = mensaje.alternatives[0]
        self.assertEqual(mimetype_html, 'text/html')
        self.assertIn('Juan Pérez', contenido_html)
        self.assertIn('001-002-000000015', contenido_html)
        self.assertIn(comp.clave_acceso, contenido_html)

        # Verifica ambos adjuntos (RIDE PDF y XML autorizado)
        self.assertEqual(len(mensaje.attachments), 2)
        nombre_pdf, bytes_pdf, mime_pdf = mensaje.attachments[0]
        nombre_xml, contenido_xml, mime_xml = mensaje.attachments[1]

        self.assertEqual(nombre_pdf, 'RIDE_001-002-000000015.pdf')
        self.assertEqual(mime_pdf, 'application/pdf')
        self.assertTrue(bytes_pdf.startswith(b'%PDF'))

        self.assertEqual(nombre_xml, 'XML_001-002-000000015.xml')
        self.assertEqual(mime_xml, 'application/xml')
        texto_xml = contenido_xml.decode('utf-8') if isinstance(contenido_xml, bytes) else contenido_xml
        self.assertIn('<autorizacion>', texto_xml)
        self.assertIn('<estado>AUTORIZADO</estado>', texto_xml)
        self.assertIn('<factura id="comprobante"', texto_xml)

        comp.refresh_from_db()
        self.assertTrue(comp.email_sent)
        self.assertIsNotNone(comp.email_sent_at)
        self.assertEqual(comp.email_error, '')

    def test_soporta_adjuntos_desde_disco_y_bytesio(self):
        comp = self._crear_comprobante_autorizado()
        with tempfile.TemporaryDirectory() as tmpdir:
            ruta_xml = Path(tmpdir) / 'autorizado.xml'
            ruta_xml.write_text('<autorizacion><estado>AUTORIZADO</estado></autorizacion>', encoding='utf-8')
            pdf_stream = io.BytesIO(b'%PDF-1.4 contenido en stream')

            resultado = enviar_correo_comprobante(
                comp,
                pdf_source=pdf_stream,
                xml_source=ruta_xml,
            )

        self.assertTrue(resultado['enviado'])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].attachments[0][1], b'%PDF-1.4 contenido en stream')

    def test_omite_envio_automatico_consumidor_final_y_sin_email(self):
        comp_cf = self._crear_comprobante_autorizado(
            secuencial='000000016',
            tipo_id='07',
            identificacion='9999999999999',
            razon_social='CONSUMIDOR FINAL',
            email='alguien@correo.com',
        )
        res_cf = enviar_correo_comprobante(comp_cf, es_reenvio_manual=False)
        self.assertFalse(res_cf['enviado'])
        self.assertTrue(res_cf['omitido'])
        self.assertEqual(res_cf['motivo'], 'consumidor_final')

        comp_sin_email = self._crear_comprobante_autorizado(
            secuencial='000000017',
            email='',
        )
        res_sin_email = enviar_correo_comprobante(comp_sin_email, es_reenvio_manual=False)
        self.assertFalse(res_sin_email['enviado'])
        self.assertTrue(res_sin_email['omitido'])
        self.assertEqual(res_sin_email['motivo'], 'sin_email_valido')
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(EMAIL_ASYNC_ENABLED=False)
    @patch('comprobantes.services.email_service.EmailMultiAlternatives.send')
    @patch('comprobantes.services.emision.procesar_comprobante_completo')
    @patch('comprobantes.services.emision.firmar_xades_bes')
    @patch('comprobantes.services.emision.descifrar_texto')
    @patch('comprobantes.services.emision.descifrar_bytes')
    def test_fallo_smtp_en_emision_no_rompe_autorizacion_y_audita_error(
        self,
        mock_desc_bytes,
        mock_desc_txt,
        mock_firmar,
        mock_sri,
        mock_send,
    ):
        mock_desc_bytes.return_value = b'p12-raw'
        mock_desc_txt.return_value = 'secret'
        mock_firmar.return_value = '<factura id="comprobante">firmado</factura>'
        mock_sri.return_value = {
            'estado_final': 'AUTORIZADO',
            'numero_autorizacion': '0312202601179001234500110010020000000021234567819',
            'fecha_autorizacion': '2026-12-03T21:30:00-05:00',
            'comprobante_autorizado': '<factura id="comprobante">autorizado</factura>',
            'mensajes': [],
        }
        mock_send.side_effect = smtplib.SMTPException('Connection timed out to smtp.gmail.com')

        payload = {
            'referencia_externa': 'VENTA-POS-500',
            'items': [
                {
                    'codigo': '78610001',
                    'descripcion': 'Cafe Molido',
                    'cantidad': '2.000',
                    'precio_unitario_sin_impuesto': '1.00',
                    'tiene_iva': True,
                    'descuento': '0',
                }
            ],
            'pagos': [{'forma_pago': 'efectivo', 'total': '2.30'}],
            'cliente': {
                'tipo_identificacion': '05',
                'identificacion': '1710034065',
                'razon_social': 'Juan Pérez',
                'direccion': 'Calle Principal 123',
                'email': 'juan.perez@correo.com',
                'telefono': '0991234567',
            },
        }

        resp = self.client_api.post('/api/comprobantes/emitir/', payload, format='json')

        # La factura DEBE responder 201 AUTORIZADO aunque el correo haya fallado
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data['estado'], Comprobante.ESTADO_AUTORIZADO)
        self.assertEqual(resp.data['email_comprador'], 'juan.perez@correo.com')
        self.assertEqual(resp.data['telefono_comprador'], '0991234567')
        self.assertFalse(resp.data['email_sent'])
        self.assertIn('SMTPException', resp.data['email_error'])

        comp = Comprobante.objects.get(pk=resp.data['id'])
        self.assertIn('Email', comp.xml_generado)
        self.assertIn('Telefono', comp.xml_generado)

    @override_settings(EMAIL_ASYNC_ENABLED=True)
    @patch('comprobantes.services.email_service._email_executor.submit')
    def test_encolar_envio_async_solo_envia_al_pool_si_es_elegible(self, mock_submit):
        comp_valido = self._crear_comprobante_autorizado(secuencial='000000020')
        encolar_envio_correo_factura(comp_valido)
        mock_submit.assert_called_once()

        mock_submit.reset_mock()
        comp_cf = self._crear_comprobante_autorizado(
            secuencial='000000021',
            tipo_id='07',
            identificacion='9999999999999',
            razon_social='CONSUMIDOR FINAL',
        )
        encolar_envio_correo_factura(comp_cf)
        mock_submit.assert_not_called()

    def test_endpoint_reenviar_correo_registrado_alternativo_y_validaciones(self):
        comp = self._crear_comprobante_autorizado(secuencial='000000030')

        # 1. Reenvio usando el correo ya registrado en el comprobante
        resp_1 = self.client_api.post(f'/api/comprobantes/{comp.id}/reenviar-correo/', {}, format='json')
        self.assertEqual(resp_1.status_code, 200)
        self.assertEqual(resp_1.data['destinatario'], 'juan.perez@correo.com')
        self.assertTrue(resp_1.data['email_sent'])
        self.assertEqual(len(mail.outbox), 1)

        # 2. Reenvio a un correo alternativo enviado en el body
        resp_2 = self.client_api.post(
            f'/api/comprobantes/{comp.id}/reenviar-correo/',
            {'email': 'contabilidad@empresa.ec'},
            format='json',
        )
        self.assertEqual(resp_2.status_code, 200)
        self.assertEqual(resp_2.data['destinatario'], 'contabilidad@empresa.ec')
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ['contabilidad@empresa.ec'])

        # 3. Rechaza reenvio si el comprobante no esta AUTORIZADO
        comp_error = self._crear_comprobante_autorizado(
            secuencial='000000031',
            estado=Comprobante.ESTADO_ERROR,
        )
        resp_3 = self.client_api.post(f'/api/comprobantes/{comp_error.id}/reenviar-correo/', {}, format='json')
        self.assertEqual(resp_3.status_code, 400)

        # 4. Rechaza si no hay correo registrado ni en el body
        comp_sin_mail = self._crear_comprobante_autorizado(secuencial='000000032', email='')
        resp_4 = self.client_api.post(f'/api/comprobantes/{comp_sin_mail.id}/reenviar-correo/', {}, format='json')
        self.assertEqual(resp_4.status_code, 400)

        # 5. Aislamiento multi-tenant (otro Emisor recibe 404)
        otro_emisor = Emisor.objects.create(
            ruc='0990098765001',
            razon_social='OTRO NEGOCIO',
            direccion_matriz='Guayaquil',
            direccion_establecimiento='Guayaquil',
        )
        client_otro = APIClient()
        client_otro.credentials(HTTP_AUTHORIZATION=f'ApiKey {otro_emisor.api_key}')
        resp_5 = client_otro.post(f'/api/comprobantes/{comp.id}/reenviar-correo/', {}, format='json')
        self.assertEqual(resp_5.status_code, 404)

    @patch('comprobantes.services.email_service.EmailMultiAlternatives.send')
    def test_endpoint_reenviar_correo_devuelve_502_si_falla_proveedor(self, mock_send):
        mock_send.side_effect = RuntimeError('Gmail API HTTP 503')
        comp = self._crear_comprobante_autorizado(secuencial='000000040')

        resp = self.client_api.post(f'/api/comprobantes/{comp.id}/reenviar-correo/', {}, format='json')
        self.assertEqual(resp.status_code, 502)
        self.assertFalse(resp.data['email_sent'])
        self.assertIn('Gmail API HTTP 503', resp.data['email_error'])
