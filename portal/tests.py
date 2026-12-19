from decimal import Decimal
import io

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from comprobantes.models import Comprobante
from emisores.models import Emisor, Establecimiento, PuntoEmision
from emisores.tests import generar_p12_prueba

User = get_user_model()
TEST_FERNET_KEY = Fernet.generate_key().decode()


@override_settings(FERNET_MASTER_KEY=TEST_FERNET_KEY)
class Fase2SuperadminYOnboardingTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(
            username='marlon_admin',
            email='marlon@admin.ec',
            password='SuperPassword123!',
        )
        self.p12_bytes = generar_p12_prueba(
            password='ClaveP12Cliente!',
            cn_titular='CLIENTE SAAS DEMO',
        )

    def _crear_png_bytes(self) -> bytes:
        img = Image.new('RGB', (320, 120), (79, 70, 229))
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        return buf.getvalue()

    def test_superadmin_crea_cliente_aislamiento_roles_y_suspension_htmx(self):
        # 1. Login de Superadmin redirige a /panel/
        resp_login = self.client.post(
            reverse('portal:login'),
            {'username': 'marlon_admin', 'password': 'SuperPassword123!'},
        )
        self.assertRedirects(resp_login, reverse('portal:superadmin_dashboard'))

        # 2. Superadmin crea una cuenta de cliente/emisor con RUC fijo
        resp_crear = self.client.post(
            reverse('portal:superadmin_crear_emisor'),
            {
                'email': 'cliente1@negocio.ec',
                'username': 'cliente1',
                'password_inicial': 'InicialSegura123!',
                'ruc': '1791234567001',
                'razon_social': '',
                'activo': 'on',
            },
        )
        self.assertRedirects(resp_crear, reverse('portal:superadmin_dashboard'))

        emisor_cliente = Emisor.objects.get(ruc='1791234567001')
        self.assertEqual(emisor_cliente.usuario.email, 'cliente1@negocio.ec')
        self.assertTrue(emisor_cliente.activo)

        # 3. El cliente inicia sesion usando su CORREO (no solo username) y NO puede entrar a /panel/
        self.client.logout()
        resp_login_cli = self.client.post(
            reverse('portal:login'),
            {'username': 'cliente1@negocio.ec', 'password': 'InicialSegura123!'},
        )
        self.assertRedirects(resp_login_cli, reverse('portal:dashboard'))

        resp_intruso = self.client.get(reverse('portal:superadmin_dashboard'))
        self.assertEqual(resp_intruso.status_code, 403)

        # 4. Superadmin suspende al cliente via HTMX y el cliente queda bloqueado en /portal/suspendido/
        self.client.force_login(self.superadmin)
        resp_toggle = self.client.post(
            reverse('portal:superadmin_toggle_emisor', args=[emisor_cliente.id]),
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(resp_toggle.status_code, 200)
        self.assertContains(resp_toggle, 'Suspendido')

        emisor_cliente.refresh_from_db()
        self.assertFalse(emisor_cliente.activo)

        self.client.force_login(emisor_cliente.usuario)
        resp_bloqueado = self.client.get(reverse('portal:nueva_factura'))
        self.assertRedirects(resp_bloqueado, reverse('portal:cuenta_suspendida'))

    def test_superadmin_vincula_su_propio_ruc_y_alterna_entre_paneles(self):
        self.client.force_login(self.superadmin)

        resp_vincular = self.client.post(
            reverse('portal:superadmin_crear_emisor'),
            {
                'vincular_a_mi_usuario': 'on',
                'ruc': '1712345678001',
                'razon_social': 'MARLON SERVICIOS SAAS',
                'activo': 'on',
            },
        )
        self.assertRedirects(resp_vincular, reverse('portal:superadmin_dashboard'))

        # En /panel/ aparece el boton para alternar a Mi Facturador
        resp_panel = self.client.get(reverse('portal:superadmin_dashboard'))
        self.assertContains(resp_panel, 'Ir a Mi Facturador (1712345678001)')

        # En /portal/ aparece el boton para volver a Panel Superadmin
        resp_portal = self.client.get(reverse('portal:dashboard'))
        self.assertEqual(resp_portal.status_code, 200)
        self.assertContains(resp_portal, 'Panel Superadmin')

    def test_flujo_onboarding_ruc_inmutable_firma_p12_guardia_y_secuenciales(self):
        usuario = User.objects.create_user('facturador1', 'f1@empresa.ec', 'Clave12345!')
        emisor = Emisor.objects.create(
            usuario=usuario,
            ruc='0991122334001',
            razon_social='',
            direccion_matriz='',
            activo=True,
        )
        punto = emisor.obtener_o_crear_punto_emision_principal()
        self.client.force_login(usuario)

        # 1. Antes de completar onboarding, Nueva Factura esta BLOQUEADA
        resp_nueva_1 = self.client.get(reverse('portal:nueva_factura'))
        self.assertEqual(resp_nueva_1.status_code, 200)
        self.assertTrue(resp_nueva_1.context['bloqueado_onboarding'])
        self.assertContains(resp_nueva_1, 'Emisión bloqueada')
        self.assertContains(resp_nueva_1, 'Falta registrar la Razón Social.')
        self.assertContains(resp_nueva_1, 'Falta cargar el certificado de firma electrónica (.p12).')

        # 2. Guarda datos fiscales + logo e intenta manipular el RUC en el POST
        logo_file = SimpleUploadedFile('logo.png', self._crear_png_bytes(), content_type='image/png')
        resp_cfg = self.client.post(
            reverse('portal:configuracion'),
            {
                'ruc': '1799999999001',  # Intento de alterar el RUC fijo
                'razon_social': 'COMERCIAL GUAYAS S.A.',
                'nombre_comercial': 'GUAYAS STORE',
                'direccion_matriz': 'Av. 9 de Octubre 500, Guayaquil',
                'email_contacto': 'ventas@guayasstore.ec',
                'telefono': '0991112233',
                'regimen': Emisor.REGIMEN_RIMPE_EMPRENDEDOR,
                'ambiente': Emisor.AMBIENTE_PRUEBAS,
                'obligado_contabilidad': 'on',
                'logo_archivo': logo_file,
            },
        )
        self.assertRedirects(resp_cfg, reverse('portal:configuracion'))

        emisor.refresh_from_db()
        # El RUC permanece intacto (inmutable)
        self.assertEqual(emisor.ruc, '0991122334001')
        self.assertEqual(emisor.razon_social, 'COMERCIAL GUAYAS S.A.')
        self.assertIsNotNone(emisor.logo_bytes)

        # El endpoint de logo sirve la imagen desde PostgreSQL
        resp_logo = self.client.get(reverse('portal:mi_logo'))
        self.assertEqual(resp_logo.status_code, 200)
        self.assertIn(resp_logo['Content-Type'], ('image/png', 'image/jpeg'))

        # Aun falta el .p12 -> Nueva Factura sigue bloqueada
        resp_nueva_2 = self.client.get(reverse('portal:nueva_factura'))
        self.assertTrue(resp_nueva_2.context['bloqueado_onboarding'])

        # 3. Subir .p12 con clave incorrecta falla sin habilitar emision
        p12_mal = SimpleUploadedFile('firma.p12', self.p12_bytes, content_type='application/x-pkcs12')
        resp_p12_err = self.client.post(
            reverse('portal:subir_certificado'),
            {'archivo_p12': p12_mal, 'password': 'ClaveIncorrecta'},
        )
        self.assertEqual(resp_p12_err.status_code, 200)
        emisor.refresh_from_db()
        self.assertIsNone(emisor.certificado_p12)

        # 4. Subir .p12 con clave correcta valida, extrae vencimiento y DESBLOQUEA Nueva Factura
        p12_ok = SimpleUploadedFile('firma.p12', self.p12_bytes, content_type='application/x-pkcs12')
        resp_p12_ok = self.client.post(
            reverse('portal:subir_certificado'),
            {'archivo_p12': p12_ok, 'password': 'ClaveP12Cliente!'},
        )
        self.assertRedirects(resp_p12_ok, reverse('portal:configuracion'))

        emisor.refresh_from_db()
        self.assertEqual(emisor.estado_certificado, Emisor.CERT_VIGENTE)
        self.assertEqual(emisor.certificado_titular, 'CLIENTE SAAS DEMO')

        resp_nueva_3 = self.client.get(reverse('portal:nueva_factura'))
        self.assertFalse(resp_nueva_3.context['bloqueado_onboarding'])
        self.assertContains(resp_nueva_3, 'Emisor habilitado para facturar')

        # 5. Configurar secuencial hacia adelante funciona, pero retroceder debajo de lo ya emitido se bloquea
        Comprobante.objects.create(
            emisor=emisor,
            punto_emision=punto,
            codigo_establecimiento='001',
            codigo_punto_emision='001',
            secuencial='000000020',
            clave_acceso='0812202601099112233400110010010000000201234567819',
            total_sin_impuestos=Decimal('10.00'),
            total_iva=Decimal('1.50'),
            importe_total=Decimal('11.50'),
            payload_original={'pagos': []},
        )

        # Intento invalido de retroceder secuencial a 15 (<= 20)
        resp_sec_invalido = self.client.post(
            reverse('portal:editar_punto_emision', args=[punto.id]),
            {
                'establecimiento': punto.establecimiento_id,
                'codigo': '001',
                'descripcion': 'Caja Principal',
                'secuencial_siguiente': '15',
                'es_principal': 'on',
                'activo': 'on',
            },
        )
        self.assertEqual(resp_sec_invalido.status_code, 200)
        punto.refresh_from_db()
        self.assertNotEqual(punto.secuencial_siguiente, 15)

        # Avance valido a 25 (>= 21)
        resp_sec_valido = self.client.post(
            reverse('portal:editar_punto_emision', args=[punto.id]),
            {
                'establecimiento': punto.establecimiento_id,
                'codigo': '001',
                'descripcion': 'Caja Principal',
                'secuencial_siguiente': '25',
                'es_principal': 'on',
                'activo': 'on',
            },
        )
        self.assertRedirects(resp_sec_valido, reverse('portal:configuracion'))
        punto.refresh_from_db()
        self.assertEqual(punto.secuencial_siguiente, 25)

        # 6. Aislamiento cross-tenant: otro emisor no puede editar establecimientos ajenos
        otro_emisor = Emisor.objects.create(ruc='1790099887001', razon_social='AJENO')
        estab_ajeno = Establecimiento.objects.create(
            emisor=otro_emisor, codigo='001', direccion='Quito'
        )
        resp_cross = self.client.post(
            reverse('portal:editar_establecimiento', args=[estab_ajeno.id]),
            {'codigo': '001', 'nombre': 'Hack', 'direccion': 'Hack', 'activo': 'on'},
        )
        self.assertEqual(resp_cross.status_code, 404)


@override_settings(
    FERNET_MASTER_KEY=TEST_FERNET_KEY,
    EMAIL_ASYNC_ENABLED=False,
    DEFAULT_FROM_EMAIL='Facturacion Plataforma <notificaciones@plataforma.ec>',
)
class Fase3CatalogosEmisionHistorialTests(TestCase):
    def setUp(self):
        p12_a = generar_p12_prueba(password='ClaveA123!', cn_titular='MARLON SAAS')
        p12_b = generar_p12_prueba(password='ClaveB123!', cn_titular='OTRO EMISOR')

        self.user_a = User.objects.create_user('marlon_ruc', 'marlon@saas.ec', 'PassA12345!')
        self.emisor_a = Emisor.objects.create(
            usuario=self.user_a,
            ruc='1712345678001',
            razon_social='MARLON DESARROLLO DE SOFTWARE',
            nombre_comercial='MARLON POS CLOUD',
            direccion_matriz='Av. República y Eloy Alfaro, Quito',
            email_contacto='soporte@marlonpos.ec',
            regimen=Emisor.REGIMEN_RIMPE_EMPRENDEDOR,
            ambiente=Emisor.AMBIENTE_PRUEBAS,
            activo=True,
        )
        self.emisor_a.cargar_certificado_p12(p12_a, 'ClaveA123!')
        self.punto_a = self.emisor_a.obtener_o_crear_punto_emision_principal()

        self.user_b = User.objects.create_user('vecino_ruc', 'vecino@tienda.ec', 'PassB12345!')
        self.emisor_b = Emisor.objects.create(
            usuario=self.user_b,
            ruc='0998765432001',
            razon_social='COMERCIAL VECINO S.A.',
            direccion_matriz='Guayaquil Centro',
            activo=True,
        )
        self.emisor_b.cargar_certificado_p12(p12_b, 'ClaveB123!')
        self.emisor_b.obtener_o_crear_punto_emision_principal()

    def test_crud_catalogos_clientes_y_productos_con_aislamiento_estricto(self):
        from portal.models import Cliente, Producto

        self.client.force_login(self.user_a)

        # 1. Crear cliente con cedula invalida falla; con RUC valido triunfa
        resp_cli_err = self.client.post(
            reverse('portal:clientes_lista'),
            {
                'tipo_identificacion': '05',
                'identificacion': '12345',  # cedula incompleta
                'razon_social': 'Cliente Malo',
                'activo': 'on',
            },
        )
        self.assertEqual(resp_cli_err.status_code, 200)
        self.assertEqual(Cliente.objects.count(), 0)

        resp_cli_ok = self.client.post(
            reverse('portal:clientes_lista'),
            {
                'tipo_identificacion': '04',
                'identificacion': '1790011223001',
                'razon_social': 'FARMACIA CLIENTE POS S.A.',
                'email': 'admin@farmaciapos.ec',
                'direccion': 'Quito Norte',
                'telefono': '0991234567',
                'activo': 'on',
            },
        )
        self.assertRedirects(resp_cli_ok, reverse('portal:clientes_lista'))
        cli_a = Cliente.objects.get(emisor=self.emisor_a, identificacion='1790011223001')

        # 2. Crear producto en Emisor A
        resp_prod_ok = self.client.post(
            reverse('portal:productos_lista'),
            {
                'codigo': 'PLAN-PRO',
                'descripcion': 'Suscripción Mensual POS Plan Pro',
                'precio_unitario': '30.00',
                'codigo_porcentaje_iva': '4',
                'activo': 'on',
            },
        )
        self.assertRedirects(resp_prod_ok, reverse('portal:productos_lista'))
        prod_a = Producto.objects.get(emisor=self.emisor_a, codigo='PLAN-PRO')
        self.assertEqual(prod_a.precio_con_iva, Decimal('34.50'))

        # 3. Emisor B puede usar el MISMO codigo 'PLAN-PRO' en su propio catalogo, pero recibe 404 sobre registros de A
        self.client.force_login(self.user_b)
        resp_prod_b = self.client.post(
            reverse('portal:productos_lista'),
            {
                'codigo': 'PLAN-PRO',
                'descripcion': 'Otro producto distinto de B',
                'precio_unitario': '10.00',
                'codigo_porcentaje_iva': '0',
                'activo': 'on',
            },
        )
        self.assertRedirects(resp_prod_b, reverse('portal:productos_lista'))

        self.assertEqual(self.client.get(reverse('portal:cliente_editar', args=[cli_a.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('portal:cliente_eliminar', args=[cli_a.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse('portal:producto_editar', args=[prod_a.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('portal:producto_eliminar', args=[prod_a.id])).status_code, 404)

        # El listado de B no expone clientes de A
        resp_lista_cli_b = self.client.get(reverse('portal:clientes_lista'))
        self.assertNotContains(resp_lista_cli_b, 'FARMACIA CLIENTE POS S.A.')

    def test_emision_manual_completa_regla_50_consumidor_final_historial_descargas_y_reenvio(self):
        from django.core import mail
        from unittest.mock import patch
        import json
        from portal.models import Cliente

        self.client.force_login(self.user_a)

        # 1. Regla SRI Ecuador: Consumidor Final > $50.00 es bloqueado sin gastar secuencial
        items_caros = json.dumps([
            {
                'codigo': 'ANUAL-01',
                'descripcion': 'Plan Anual POS',
                'cantidad': 1,
                'precio_unitario_sin_impuesto': 60,
                'descuento': 0,
                'codigo_porcentaje_iva': '4',
            }
        ])
        resp_cf_caro = self.client.post(
            reverse('portal:nueva_factura'),
            {
                'punto_emision_id': str(self.punto_a.id),
                'es_consumidor_final': '1',
                'forma_pago': '01',
                'items_json': items_caros,
            },
        )
        self.assertEqual(resp_cf_caro.status_code, 200)
        self.assertContains(resp_cf_caro, 'supera los $50.00')
        self.punto_a.refresh_from_db()
        self.assertEqual(self.punto_a.secuencial_siguiente, 1)

        # 2. Emision manual exitosa a cliente identificado + auto-guardado en catalogo
        items_suscripcion = json.dumps([
            {
                'codigo': 'POS-MENSUAL',
                'descripcion': 'Suscripción Mensual POS Diciembre',
                'cantidad': 1,
                'precio_unitario_sin_impuesto': 25.00,
                'descuento': 5.00,
                'codigo_porcentaje_iva': '4',
            }
        ])
        with patch('comprobantes.services.emision.procesar_comprobante_completo') as mock_sri:
            mock_sri.return_value = {
                'estado_final': 'AUTORIZADO',
                'numero_autorizacion': '0812202601171234567800110010010000000011234567815',
                'fecha_autorizacion': '2026-12-08T20:30:00-05:00',
                'comprobante_autorizado': '',
                'mensajes': [],
            }
            resp_emitir = self.client.post(
                reverse('portal:nueva_factura'),
                {
                    'punto_emision_id': str(self.punto_a.id),
                    'es_consumidor_final': '0',
                    'tipo_identificacion': '04',
                    'identificacion': '1792233445001',
                    'razon_social': 'MINIMARKET EL SOL S.A.S.',
                    'email': 'facturas@elsol.ec',
                    'direccion': 'Av. Shyris N36-120',
                    'telefono': '0987654321',
                    'guardar_en_catalogo': 'on',
                    'forma_pago': '20',
                    'plazo': '',
                    'unidad_tiempo': 'dias',
                    'items_json': items_suscripcion,
                },
            )

        comp = Comprobante.objects.get(emisor=self.emisor_a)
        self.assertRedirects(resp_emitir, reverse('portal:comprobante_detalle', args=[comp.id]))
        self.assertEqual(comp.estado, Comprobante.ESTADO_AUTORIZADO)
        self.assertEqual(comp.numero_comprobante, '001-001-000000001')
        self.assertEqual(comp.importe_total, Decimal('23.00'))

        # El cliente quedo guardado automaticamente en el catalogo de Emisor A
        self.assertTrue(
            Cliente.objects.filter(emisor=self.emisor_a, identificacion='1792233445001').exists()
        )
        # Y se envio el correo automatico
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['facturas@elsol.ec'])
        self.assertEqual(mail.outbox[0].reply_to, ['soporte@marlonpos.ec'])

        # 3. Historial con filtros
        resp_hist = self.client.get(
            reverse('portal:comprobantes_lista'),
            {'q': 'MINIMARKET', 'estado': 'AUTORIZADO'},
        )
        self.assertEqual(resp_hist.status_code, 200)
        self.assertContains(resp_hist, '001-001-000000001')

        # 4. Descarga de RIDE PDF y XML Autorizado
        resp_pdf = self.client.get(reverse('portal:comprobante_ride', args=[comp.id]) + '?dl=1')
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertEqual(resp_pdf['Content-Type'], 'application/pdf')
        self.assertTrue(resp_pdf.content.startswith(b'%PDF'))

        resp_xml = self.client.get(reverse('portal:comprobante_xml', args=[comp.id]))
        self.assertEqual(resp_xml.status_code, 200)
        self.assertIn(b'<autorizacion>', resp_xml.content)
        self.assertIn(b'AUTORIZADO', resp_xml.content)

        # 5. Reenvio manual a un correo alternativo desde el Portal
        resp_reenvio = self.client.post(
            reverse('portal:comprobante_reenviar_correo', args=[comp.id]),
            {'email': 'contador@elsol.ec'},
        )
        self.assertRedirects(resp_reenvio, reverse('portal:comprobante_detalle', args=[comp.id]))
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, ['contador@elsol.ec'])

        # 6. Aislamiento estricto: Emisor B recibe 404 en detalle, RIDE, XML, reenvio y reintento de Emisor A
        self.client.force_login(self.user_b)
        self.assertEqual(self.client.get(reverse('portal:comprobante_detalle', args=[comp.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse('portal:comprobante_ride', args=[comp.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse('portal:comprobante_xml', args=[comp.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('portal:comprobante_reenviar_correo', args=[comp.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('portal:comprobante_reintentar_sri', args=[comp.id])).status_code, 404)

        resp_hist_b = self.client.get(reverse('portal:comprobantes_lista'))
        self.assertNotContains(resp_hist_b, 'MINIMARKET EL SOL')

    def test_flujo_portal_notas_credito_parcial_total_kpis_y_aislamiento(self):
        from django.core import mail
        from unittest.mock import patch
        import json

        self.client.force_login(self.user_a)

        # 1. Emitimos una factura autorizada de 2 unidades x $20.00 + 15% IVA = $46.00
        items_fac = json.dumps([
            {
                'codigo': 'LIC-POS',
                'descripcion': 'Licencia Terminal POS',
                'cantidad': 2,
                'precio_unitario_sin_impuesto': 20.00,
                'descuento': 0,
                'codigo_porcentaje_iva': '4',
            }
        ])
        with patch('comprobantes.services.emision.procesar_comprobante_completo') as mock_sri:
            mock_sri.return_value = {
                'estado_final': 'AUTORIZADO',
                'numero_autorizacion': '1912202601171234567800110010010000000011234567815',
                'fecha_autorizacion': '2026-12-19T10:00:00-05:00',
                'comprobante_autorizado': '',
                'mensajes': [],
            }
            self.client.post(
                reverse('portal:nueva_factura'),
                {
                    'punto_emision_id': str(self.punto_a.id),
                    'es_consumidor_final': '0',
                    'tipo_identificacion': '04',
                    'identificacion': '1792233445001',
                    'razon_social': 'FERRETERÍA CENTRAL S.A.',
                    'email': 'pagos@ferreteriacentral.ec',
                    'direccion': 'Quito',
                    'telefono': '0991112223',
                    'forma_pago': '20',
                    'items_json': items_fac,
                },
            )

        factura = Comprobante.objects.get(emisor=self.emisor_a, tipo_comprobante='01')
        self.assertEqual(factura.importe_total, Decimal('46.00'))

        # El detalle de la factura muestra el boton "Emitir Nota de Crédito"
        resp_det_fac = self.client.get(reverse('portal:comprobante_detalle', args=[factura.id]))
        self.assertContains(resp_det_fac, 'Emitir Nota de Crédito')

        # 2. Abrir pantalla de Nueva Nota de Credito preseleccionando ?factura=<id>
        resp_form_nc = self.client.get(reverse('portal:nueva_nota_credito') + f'?factura={factura.id}')
        self.assertEqual(resp_form_nc.status_code, 200)
        self.assertContains(resp_form_nc, '001-001-000000001')
        self.assertEqual(
            resp_form_nc.context['facturas_elegibles'][0]['razon_social'],
            'FERRETERÍA CENTRAL S.A.',
        )

        # 3. Emitir Nota de Credito parcial por 1 unidad ($23.00)
        items_nc_1 = json.dumps([
            {
                'codigo': 'LIC-POS',
                'descripcion': 'Licencia Terminal POS',
                'cantidad': 1,
                'precio_unitario_sin_impuesto': 20.00,
                'descuento': 0,
                'codigo_porcentaje_iva': '4',
            }
        ])
        mail.outbox.clear()
        with patch('comprobantes.services.emision.procesar_comprobante_completo') as mock_sri:
            mock_sri.return_value = {
                'estado_final': 'AUTORIZADO',
                'numero_autorizacion': '1912202604171234567800110010010000000011234567818',
                'fecha_autorizacion': '2026-12-19T11:00:00-05:00',
                'comprobante_autorizado': '',
                'mensajes': [],
            }
            resp_emitir_nc1 = self.client.post(
                reverse('portal:nueva_nota_credito'),
                {
                    'punto_emision_id': str(self.punto_a.id),
                    'modo_sustento': 'interna',
                    'factura_id': str(factura.id),
                    'motivo': 'Devolución parcial de 1 terminal',
                    'email': 'pagos@ferreteriacentral.ec',
                    'items_json': items_nc_1,
                },
            )

        nc1 = Comprobante.objects.get(emisor=self.emisor_a, tipo_comprobante='04')
        self.assertRedirects(resp_emitir_nc1, reverse('portal:comprobante_detalle', args=[nc1.id]))
        self.assertEqual(nc1.importe_total, Decimal('23.00'))
        self.assertEqual(nc1.num_doc_modificado, factura.numero_comprobante)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Nota de Crédito Electrónica', mail.outbox[0].subject)

        # La factura ahora refleja acreditacion parcial ($23.00) y saldo $23.00
        resp_det_fac_2 = self.client.get(reverse('portal:comprobante_detalle', args=[factura.id]))
        self.assertContains(resp_det_fac_2, 'Acreditada parcialmente')
        self.assertContains(resp_det_fac_2, 'Devolución parcial de 1 terminal')

        # Dashboard calcula facturado ($46.00), notas de credito ($23.00) y neto ($23.00) sin mezclar ventas
        resp_dash = self.client.get(reverse('portal:dashboard'))
        self.assertEqual(resp_dash.context['resumen']['monto_autorizado'], Decimal('46.00'))
        self.assertEqual(resp_dash.context['resumen']['monto_notas_credito'], Decimal('23.00'))
        self.assertEqual(resp_dash.context['resumen']['monto_neto'], Decimal('23.00'))

        # Filtro del historial por tipo='04' muestra solo Notas de Credito
        resp_lista_nc = self.client.get(reverse('portal:comprobantes_lista'), {'tipo': '04'})
        self.assertEqual(len(resp_lista_nc.context['comprobantes']), 1)
        self.assertEqual(resp_lista_nc.context['comprobantes'][0].id, nc1.id)

        # 4. Aislamiento cross-tenant: Emisor B recibe 404 si intenta abrir ?factura=<id de Emisor A>
        self.client.force_login(self.user_b)
        resp_ajena = self.client.get(reverse('portal:nueva_nota_credito') + f'?factura={factura.id}')
        self.assertEqual(resp_ajena.status_code, 404)
