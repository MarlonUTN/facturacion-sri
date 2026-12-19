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


@override_settings(EMAIL_ASYNC_ENABLED=False)
class NotaCreditoAPITests(TestCase):
    def setUp(self):
        from cryptography.fernet import Fernet
        from emisores.tests import generar_p12_prueba

        self.fernet_key = Fernet.generate_key().decode()
        self.override = override_settings(FERNET_MASTER_KEY=self.fernet_key)
        self.override.enable()

        self.emisor = Emisor.objects.create(
            ruc='1790012345001',
            razon_social='COMERCIAL DEMO S.A.',
            nombre_comercial='TIENDA DEMO',
            direccion_matriz='Av. Amazonas N34-123',
            direccion_establecimiento='Av. Amazonas N34-123',
            codigo_establecimiento='001',
            codigo_punto_emision='002',
            contribuyente_especial='5368',
            obligado_contabilidad=True,
            ambiente=Emisor.AMBIENTE_PRUEBAS,
        )
        p12_bytes = generar_p12_prueba(password='ClaveTest123!', cn_titular='COMERCIAL DEMO S.A.')
        self.emisor.cargar_certificado_p12(p12_bytes, 'ClaveTest123!')

        self.client_api = APIClient()
        self.client_api.credentials(HTTP_AUTHORIZATION=f'ApiKey {self.emisor.api_key}')

    def tearDown(self):
        self.override.disable()

    def _emitir_factura_base(
        self,
        *,
        referencia='VENTA-POS-100',
        es_cf=False,
        estado_sri='AUTORIZADO',
    ) -> dict:
        cliente = (
            {
                'tipo_identificacion': '07',
                'identificacion': '9999999999999',
                'razon_social': 'CONSUMIDOR FINAL',
            }
            if es_cf
            else {
                'tipo_identificacion': '05',
                'identificacion': '1710034065',
                'razon_social': 'María Gómez',
                'direccion': 'Av. Colón E4-10',
                'email': 'maria.gomez@cliente.ec',
                'telefono': '0998877665',
            }
        )
        payload = {
            'referencia_externa': referencia,
            'cliente': cliente,
            'items': [
                {
                    'codigo': 'PROD-A',
                    'descripcion': 'Audífonos Inalámbricos',
                    'cantidad': '2.00',
                    'precio_unitario_sin_impuesto': '10.00',
                    'tiene_iva': True,
                    'descuento': '0.00',
                }
            ],
            'pagos': [{'forma_pago': 'efectivo', 'total': '23.00'}],
        }
        with patch('comprobantes.services.emision.procesar_comprobante_completo') as mock_sri:
            mock_sri.return_value = {
                'estado_final': estado_sri,
                'numero_autorizacion': '1912202601179001234500110010020000000011234567811' if estado_sri == 'AUTORIZADO' else '',
                'fecha_autorizacion': '2026-12-19T11:40:00-05:00' if estado_sri == 'AUTORIZADO' else '',
                'comprobante_autorizado': '',
                'mensajes': [] if estado_sri == 'AUTORIZADO' else ['ERROR PRUEBA'],
            }
            resp = self.client_api.post('/api/comprobantes/emitir/', payload, format='json')
        self.assertEqual(resp.status_code, 201)
        return resp.data

    def test_devolucion_total_automatica_xml_xsd_firma_secuenciales_ride_y_correo(self):
        from lxml import etree

        fac_data = self._emitir_factura_base(referencia='VENTA-TOTAL-01')
        factura_id = fac_data['id']
        mail.outbox.clear()

        with patch('comprobantes.services.emision.procesar_comprobante_completo') as mock_sri:
            mock_sri.return_value = {
                'estado_final': 'AUTORIZADO',
                'numero_autorizacion': '1912202604179001234500110010020000000018765432115',
                'fecha_autorizacion': '2026-12-19T12:00:00-05:00',
                'comprobante_autorizado': '',
                'mensajes': [],
            }
            # Sin enviar `items`, el POS solicita cancelacion / devolucion total
            resp_nc = self.client_api.post(
                f'/api/comprobantes/{factura_id}/nota-credito/',
                {
                    'referencia_externa': 'DEV-POS-TOTAL-01',
                    'motivo': 'Devolución total de mercadería por cliente',
                },
                format='json',
            )

        self.assertEqual(resp_nc.status_code, 201)
        self.assertEqual(resp_nc.data['tipo_comprobante'], '04')
        self.assertEqual(resp_nc.data['estado'], 'AUTORIZADO')
        self.assertEqual(resp_nc.data['secuencial'], '000000001')
        self.assertEqual(resp_nc.data['num_doc_modificado'], '001-002-000000001')
        self.assertEqual(resp_nc.data['importe_total'], '23.00')
        # Digitos 9 y 10 (indice 8:10) de la clave de acceso deben ser '04'
        self.assertEqual(resp_nc.data['clave_acceso'][8:10], '04')

        nc_obj = Comprobante.objects.get(pk=resp_nc.data['id'])
        # Verifica estructura y secuencia XSD estricta NotaCredito_V1.1.0.xsd
        raiz = etree.fromstring(nc_obj.xml_generado.encode('utf-8'))
        self.assertEqual(raiz.tag, 'notaCredito')
        self.assertEqual(raiz.attrib.get('version'), '1.1.0')
        self.assertEqual(raiz.findtext('infoTributaria/codDoc'), '04')

        info_nc = raiz.find('infoNotaCredito')
        tags_info_nc = [el.tag for el in info_nc]
        self.assertEqual(
            tags_info_nc,
            [
                'fechaEmision',
                'dirEstablecimiento',
                'tipoIdentificacionComprador',
                'razonSocialComprador',
                'identificacionComprador',
                'contribuyenteEspecial',
                'obligadoContabilidad',
                'codDocModificado',
                'numDocModificado',
                'fechaEmisionDocSustento',
                'totalSinImpuestos',
                'valorModificacion',
                'moneda',
                'totalConImpuestos',
                'motivo',
            ],
        )
        self.assertEqual(info_nc.findtext('codDocModificado'), '01')
        self.assertEqual(info_nc.findtext('numDocModificado'), '001-002-000000001')
        self.assertEqual(info_nc.findtext('valorModificacion'), '23.00')
        self.assertEqual(raiz.findtext('detalles/detalle/codigoInterno'), 'PROD-A')

        # El XML firmado contiene Signature XAdES-BES
        self.assertIn('Signature', nc_obj.xml_firmado)

        # El secuencial de facturas NO se altero al emitir una Nota de Credito
        punto = self.emisor.obtener_o_crear_punto_emision_principal()
        punto.refresh_from_db()
        self.assertEqual(punto.secuencial_siguiente, 2)
        self.assertEqual(punto.secuencial_nota_credito_siguiente, 2)

        # RIDE PDF de la Nota de Credito y correo automatico enviados
        resp_ride = self.client_api.get(f'/api/comprobantes/{nc_obj.id}/ride/')
        self.assertEqual(resp_ride.status_code, 200)
        self.assertIn('nota_credito_000000001.pdf', resp_ride['Content-Disposition'])
        self.assertTrue(resp_ride.content.startswith(b'%PDF'))

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Nota de Crédito Electrónica No. 001-002-000000001', mail.outbox[0].subject)
        self.assertIn('001-002-000000001', mail.outbox[0].body)

        # Consulta de estado de la factura original refleja saldo 0.00
        resp_det = self.client_api.get(f'/api/comprobantes/{factura_id}/')
        self.assertEqual(resp_det.status_code, 200)
        self.assertEqual(resp_det.data['monto_acreditado'], '23.00')
        self.assertEqual(resp_det.data['saldo_disponible_nc'], '0.00')
        self.assertFalse(resp_det.data['puede_emitir_nota_credito'])
        self.assertEqual(len(resp_det.data['notas_credito']), 1)

    def test_devoluciones_parciales_control_de_saldo_y_restricciones_sri(self):
        # 1. Bloqueo sobre Consumidor Final
        fac_cf = self._emitir_factura_base(referencia='VENTA-CF-01', es_cf=True)
        resp_cf = self.client_api.post(
            '/api/comprobantes/notas-credito/emitir/',
            {'factura_id': fac_cf['id'], 'motivo': 'Intento inválido CF'},
            format='json',
        )
        self.assertEqual(resp_cf.status_code, 400)
        self.assertEqual(resp_cf.data['codigo'], 'consumidor_final_no_permitido')

        # 2. Bloqueo sobre factura NO AUTORIZADA
        fac_err = self._emitir_factura_base(referencia='VENTA-ERR-01', estado_sri='NO_AUTORIZADO')
        resp_no_aut = self.client_api.post(
            '/api/comprobantes/notas-credito/emitir/',
            {'factura_id': fac_err['id'], 'motivo': 'Intento sobre no autorizada'},
            format='json',
        )
        self.assertEqual(resp_no_aut.status_code, 400)
        self.assertEqual(resp_no_aut.data['codigo'], 'factura_no_autorizada')

        # 3. Devolucion parcial (1 unidad de 2 = $11.50) por referencia_externa del POS
        fac_ok = self._emitir_factura_base(referencia='VENTA-PARCIAL-01')
        with patch('comprobantes.services.emision.procesar_comprobante_completo') as mock_sri:
            mock_sri.return_value = {
                'estado_final': 'AUTORIZADO',
                'numero_autorizacion': '1912202604179001234500110010020000000018765432115',
                'fecha_autorizacion': '2026-12-19T12:10:00-05:00',
                'comprobante_autorizado': '',
                'mensajes': [],
            }
            resp_parcial_1 = self.client_api.post(
                '/api/comprobantes/notas-credito/emitir/',
                {
                    'referencia_externa': 'NC-PARCIAL-1',
                    'factura_referencia_externa': 'VENTA-PARCIAL-01',
                    'motivo': 'Devolución de 1 unidad defectuosa',
                    'items': [
                        {
                            'codigo': 'PROD-A',
                            'descripcion': 'Audífonos Inalámbricos',
                            'cantidad': '1.00',
                            'precio_unitario_sin_impuesto': '10.00',
                            'tiene_iva': True,
                        }
                    ],
                },
                format='json',
            )
        self.assertEqual(resp_parcial_1.status_code, 201)
        self.assertEqual(resp_parcial_1.data['importe_total'], '11.50')

        # 4. Intentar acreditar las 2 unidades ahora ($23.00 > saldo $11.50) se bloquea sin gastar secuencial
        punto = self.emisor.obtener_o_crear_punto_emision_principal()
        punto.refresh_from_db()
        sec_antes = punto.secuencial_nota_credito_siguiente

        resp_exceso = self.client_api.post(
            '/api/comprobantes/notas-credito/emitir/',
            {
                'factura_referencia_externa': 'VENTA-PARCIAL-01',
                'motivo': 'Intento que excede saldo',
            },
            format='json',
        )
        self.assertEqual(resp_exceso.status_code, 400)
        self.assertEqual(resp_exceso.data['codigo'], 'monto_excede_factura')
        punto.refresh_from_db()
        self.assertEqual(punto.secuencial_nota_credito_siguiente, sec_antes)

        # 5. Nota de Credito sobre factura externa (sistema anterior)
        with patch('comprobantes.services.emision.procesar_comprobante_completo') as mock_sri:
            mock_sri.return_value = {
                'estado_final': 'AUTORIZADO',
                'numero_autorizacion': '1912202604179001234500110010020000000028765432116',
                'fecha_autorizacion': '2026-12-19T12:20:00-05:00',
                'comprobante_autorizado': '',
                'mensajes': [],
            }
            resp_ext = self.client_api.post(
                '/api/comprobantes/notas-credito/emitir/',
                {
                    'num_doc_modificado': '001-001-000000999',
                    'fecha_emision_doc_sustento': '2026-11-15',
                    'motivo': 'Devolución factura sistema anterior',
                    'cliente': {
                        'tipo_identificacion': '04',
                        'identificacion': '1792233445001',
                        'razon_social': 'DISTRIBUIDORA NORTE S.A.',
                        'email': 'compras@distnorte.ec',
                    },
                    'items': [
                        {
                            'codigo': 'EXT-01',
                            'descripcion': 'Mercadería lote anterior',
                            'cantidad': '1',
                            'precio_unitario_sin_impuesto': '50.00',
                            'codigo_porcentaje_iva': '4',
                        }
                    ],
                },
                format='json',
            )
        self.assertEqual(resp_ext.status_code, 201)
        self.assertEqual(resp_ext.data['num_doc_modificado'], '001-001-000000999')
        self.assertIsNone(resp_ext.data['comprobante_modificado_id'])
