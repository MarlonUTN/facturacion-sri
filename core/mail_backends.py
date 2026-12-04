"""
Backend de correo para Django que envia mensajes usando la API REST de
Gmail sobre HTTPS (puerto 443) con OAuth2.

Pensado para despliegues como Render Free Tier donde los puertos SMTP
salientes (25, 465, 587) estan bloqueados por firewall, manteniendo
compatibilidad total con EmailMessage / EmailMultiAlternatives (HTML,
texto plano y adjuntos MIME como PDF y XML).
"""

import base64
from email.policy import SMTP as SMTP_POLICY
import logging
import threading
import time

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)

OAUTH_TOKEN_URL = 'https://oauth2.googleapis.com/token'
GMAIL_SEND_URL = 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send'

_token_lock = threading.Lock()
_token_cache = {
    'cache_key': None,
    'access_token': None,
    'expires_at': 0.0,
}


def limpiar_cache_token_gmail():
    """Util para tests unitarios o rotacion de credenciales en caliente."""
    with _token_lock:
        _token_cache['cache_key'] = None
        _token_cache['access_token'] = None
        _token_cache['expires_at'] = 0.0


class GmailAPIEmailBackend(BaseEmailBackend):
    """
    Envia instancias EmailMessage / EmailMultiAlternatives codificando su
    representacion RFC 2822 completa en base64url hacia Gmail REST API.
    """

    def __init__(
        self,
        client_id=None,
        client_secret=None,
        refresh_token=None,
        timeout=None,
        fail_silently=False,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.fail_silently = fail_silently
        self.client_id = (
            getattr(settings, 'GMAIL_CLIENT_ID', '') if client_id is None else client_id
        )
        self.client_secret = (
            getattr(settings, 'GMAIL_CLIENT_SECRET', '') if client_secret is None else client_secret
        )
        self.refresh_token = (
            getattr(settings, 'GMAIL_REFRESH_TOKEN', '') if refresh_token is None else refresh_token
        )
        self.timeout = (
            getattr(settings, 'EMAIL_DEFAULT_TIMEOUT', 10) if timeout is None else timeout
        )

    def _validar_credenciales(self):
        faltantes = []
        if not self.client_id:
            faltantes.append('GMAIL_CLIENT_ID')
        if not self.client_secret:
            faltantes.append('GMAIL_CLIENT_SECRET')
        if not self.refresh_token:
            faltantes.append('GMAIL_REFRESH_TOKEN')
        if faltantes:
            raise RuntimeError(
                f"Faltan credenciales para Gmail API: {', '.join(faltantes)}."
            )

    def _obtener_access_token(self, forzar_refresco=False) -> str:
        self._validar_credenciales()
        cache_key = (self.client_id, self.refresh_token)

        with _token_lock:
            ahora = time.monotonic()
            if (
                not forzar_refresco
                and _token_cache['cache_key'] == cache_key
                and _token_cache['access_token']
                and ahora < _token_cache['expires_at']
            ):
                return _token_cache['access_token']

            respuesta = requests.post(
                OAUTH_TOKEN_URL,
                data={
                    'client_id': self.client_id,
                    'client_secret': self.client_secret,
                    'refresh_token': self.refresh_token,
                    'grant_type': 'refresh_token',
                },
                timeout=self.timeout,
            )

            if respuesta.status_code >= 400:
                raise RuntimeError(
                    f'Error obteniendo access_token OAuth2 de Gmail '
                    f'(HTTP {respuesta.status_code}): {respuesta.text}'
                )

            datos = respuesta.json()
            access_token = datos.get('access_token')
            if not access_token:
                raise RuntimeError('La respuesta OAuth2 de Google no incluyo access_token.')

            expires_in = int(datos.get('expires_in', 3600))
            _token_cache['cache_key'] = cache_key
            _token_cache['access_token'] = access_token
            _token_cache['expires_at'] = time.monotonic() + max(expires_in - 60, 0)
            return access_token

    def _enviar_mensaje_individual(self, email_message) -> bool:
        if not email_message.recipients():
            return False

        mime_bytes = email_message.message().as_bytes(policy=SMTP_POLICY)
        raw_b64 = base64.urlsafe_b64encode(mime_bytes).decode('ascii')

        access_token = self._obtener_access_token(forzar_refresco=False)
        respuesta = requests.post(
            GMAIL_SEND_URL,
            headers={'Authorization': f'Bearer {access_token}'},
            json={'raw': raw_b64},
            timeout=self.timeout,
        )

        # Si el token fue revocado o expiro antes de lo previsto, refrescamos una vez
        if respuesta.status_code == 401:
            access_token = self._obtener_access_token(forzar_refresco=True)
            respuesta = requests.post(
                GMAIL_SEND_URL,
                headers={'Authorization': f'Bearer {access_token}'},
                json={'raw': raw_b64},
                timeout=self.timeout,
            )

        if respuesta.status_code >= 400:
            raise RuntimeError(
                f'Error enviando correo por Gmail API '
                f'(HTTP {respuesta.status_code}): {respuesta.text}'
            )

        return True

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        enviados = 0
        for mensaje in email_messages:
            try:
                if self._enviar_mensaje_individual(mensaje):
                    enviados += 1
            except Exception:
                logger.exception('Fallo al enviar mensaje mediante GmailAPIEmailBackend')
                if not self.fail_silently:
                    raise
        return enviados
