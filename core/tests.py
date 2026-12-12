import base64
from email import message_from_bytes
from unittest.mock import MagicMock, patch

from django.core.mail import EmailMultiAlternatives
from django.test import SimpleTestCase

from core.mail_backends import (
    GMAIL_SEND_URL,
    OAUTH_TOKEN_URL,
    GmailAPIEmailBackend,
    limpiar_cache_token_gmail,
)


class GmailAPIEmailBackendTests(SimpleTestCase):
    def setUp(self):
        limpiar_cache_token_gmail()

    def tearDown(self):
        limpiar_cache_token_gmail()

    @patch('core.mail_backends.requests.post')
    def test_envia_mime_completo_con_html_y_adjuntos_y_cachea_token(self, mock_post):
        resp_token = MagicMock(status_code=200)
        resp_token.json.return_value = {'access_token': 'tok-123', 'expires_in': 3600}

        resp_send_1 = MagicMock(status_code=200)
        resp_send_2 = MagicMock(status_code=200)
        mock_post.side_effect = [resp_token, resp_send_1, resp_send_2]

        backend = GmailAPIEmailBackend(
            client_id='cid',
            client_secret='csecret',
            refresh_token='rtoken',
            timeout=10,
        )

        msg = EmailMultiAlternatives(
            subject='Factura 001-001-000000001',
            body='Texto plano de prueba',
            from_email='Facturacion <emisor@gmail.com>',
            to=['cliente@correo.com'],
        )
        msg.attach_alternative('<p>HTML de prueba</p>', 'text/html')
        msg.attach('RIDE_001.pdf', b'%PDF-1.4 fake', 'application/pdf')
        msg.attach('XML_001.xml', b'<autorizacion/>', 'application/xml')

        enviados_1 = backend.send_messages([msg])
        enviados_2 = backend.send_messages([msg])

        self.assertEqual(enviados_1, 1)
        self.assertEqual(enviados_2, 1)
        # 1 llamada OAuth2 + 2 llamadas de envio (el segundo reutiliza cache)
        self.assertEqual(mock_post.call_count, 3)
        self.assertEqual(mock_post.call_args_list[0].args[0], OAUTH_TOKEN_URL)
        self.assertEqual(mock_post.call_args_list[1].args[0], GMAIL_SEND_URL)

        envio_kwargs = mock_post.call_args_list[1].kwargs
        self.assertEqual(envio_kwargs['headers']['Authorization'], 'Bearer tok-123')
        raw_mime = base64.urlsafe_b64decode(envio_kwargs['json']['raw'])
        parsed = message_from_bytes(raw_mime)
        self.assertEqual(parsed['To'], 'cliente@correo.com')

        nombres_adjuntos = [
            part.get_filename() for part in parsed.walk() if part.get_filename()
        ]
        self.assertIn('RIDE_001.pdf', nombres_adjuntos)
        self.assertIn('XML_001.xml', nombres_adjuntos)

    @patch('core.mail_backends.requests.post')
    def test_reintenta_refrescando_token_si_gmail_devuelve_401(self, mock_post):
        resp_token_1 = MagicMock(status_code=200)
        resp_token_1.json.return_value = {'access_token': 'tok-viejo', 'expires_in': 3600}
        resp_401 = MagicMock(status_code=401, text='Unauthorized')
        resp_token_2 = MagicMock(status_code=200)
        resp_token_2.json.return_value = {'access_token': 'tok-nuevo', 'expires_in': 3600}
        resp_ok = MagicMock(status_code=200)

        mock_post.side_effect = [resp_token_1, resp_401, resp_token_2, resp_ok]

        backend = GmailAPIEmailBackend(
            client_id='cid',
            client_secret='csecret',
            refresh_token='rtoken',
        )
        msg = EmailMultiAlternatives('Asunto', 'Cuerpo', 'a@gmail.com', ['b@correo.com'])
        self.assertEqual(backend.send_messages([msg]), 1)
        self.assertEqual(mock_post.call_count, 4)

    def test_falla_si_faltan_credenciales_y_respeta_fail_silently(self):
        msg = EmailMultiAlternatives('Asunto', 'Cuerpo', 'a@gmail.com', ['b@correo.com'])

        backend_estricto = GmailAPIEmailBackend(client_id='', client_secret='', refresh_token='')
        with self.assertRaises(RuntimeError):
            backend_estricto.send_messages([msg])

        backend_silencioso = GmailAPIEmailBackend(
            client_id='', client_secret='', refresh_token='', fail_silently=True
        )
        self.assertEqual(backend_silencioso.send_messages([msg]), 0)


import os
from io import StringIO
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase


class EnsureSuperuserCommandTests(TestCase):
    def test_creacion_idempotencia_omision_y_reset_password(self):
        User = get_user_model()

        # 1. Si no hay variables configuradas, omite sin fallar
        with patch.dict(
            os.environ,
            {
                'DJANGO_SUPERUSER_USERNAME': '',
                'DJANGO_SUPERUSER_EMAIL': '',
                'DJANGO_SUPERUSER_PASSWORD': '',
            },
        ):
            call_command('ensure_superuser', stdout=StringIO())
            self.assertEqual(User.objects.count(), 0)

        # 2. Primer arranque: crea el superusuario
        env_crear = {
            'DJANGO_SUPERUSER_USERNAME': 'marlon_sa',
            'DJANGO_SUPERUSER_EMAIL': 'marlon@sri.ec',
            'DJANGO_SUPERUSER_PASSWORD': 'ClaveInicialRender2026!',
            'DJANGO_SUPERUSER_RESET_PASSWORD': 'False',
        }
        with patch.dict(os.environ, env_crear):
            call_command('ensure_superuser', stdout=StringIO())

        admin = User.objects.get(username='marlon_sa')
        self.assertTrue(admin.is_superuser)
        self.assertTrue(admin.is_staff)
        self.assertTrue(admin.check_password('ClaveInicialRender2026!'))

        # 3. Segundo arranque (idempotente): si el usuario cambio su clave en la web, NO la pisa
        admin.set_password('ClaveCambiadaEnWeb999!')
        admin.save()
        with patch.dict(os.environ, env_crear):
            call_command('ensure_superuser', stdout=StringIO())

        admin.refresh_from_db()
        self.assertTrue(admin.check_password('ClaveCambiadaEnWeb999!'))

        # 4. Si activa DJANGO_SUPERUSER_RESET_PASSWORD=True, fuerza el reseteo desde Render
        with patch.dict(
            os.environ,
            {**env_crear, 'DJANGO_SUPERUSER_RESET_PASSWORD': 'True'},
        ):
            call_command('ensure_superuser', stdout=StringIO())

        admin.refresh_from_db()
        self.assertTrue(admin.check_password('ClaveInicialRender2026!'))
