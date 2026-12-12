"""
Servicios de validacion y procesamiento en memoria para activos sensibles o
persistidos en base de datos del Emisor (certificado .p12 y logo corporativo),
evitando depender del sistema de archivos efimero de Render.
"""

import io
from datetime import datetime, timezone as dt_timezone

from cryptography import x509
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from PIL import Image, UnidentifiedImageError


class CertificadoInvalidoError(ValueError):
    """El archivo .p12, su clave o su vigencia no son validos para firmar."""


class LogoInvalidoError(ValueError):
    """El archivo subido no es una imagen valida o soportada."""


def _extraer_cn_o_rfc4514(name: x509.Name) -> str:
    atributos_cn = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    if atributos_cn:
        valor = atributos_cn[0].value
        return valor if isinstance(valor, str) else valor.decode('utf-8', errors='replace')
    return name.rfc4514_string()


def validar_y_extraer_p12(
    p12_bytes: bytes,
    password: str,
    *,
    permitir_vencido: bool = False,
) -> dict:
    """
    Abre un contenedor PKCS#12 (.p12 / .pfx) en memoria, verifica que contenga
    clave privada y certificado X.509, y devuelve sus metadatos de vigencia.
    """
    if not p12_bytes:
        raise CertificadoInvalidoError('El archivo del certificado está vacío.')
    if password is None or password == '':
        raise CertificadoInvalidoError('Debes proporcionar la contraseña del certificado .p12.')

    try:
        clave_privada, certificado, _ = pkcs12.load_key_and_certificates(
            p12_bytes,
            password.encode('utf-8'),
        )
    except Exception as exc:
        raise CertificadoInvalidoError(
            'No se pudo abrir el certificado .p12 con la contraseña indicada. '
            'Verifica que el archivo y la clave sean correctos.'
        ) from exc

    if clave_privada is None or certificado is None:
        raise CertificadoInvalidoError(
            'El archivo .p12 no contiene una clave privada y un certificado X.509 válidos.'
        )

    fecha_inicio = getattr(certificado, 'not_valid_before_utc', None)
    if fecha_inicio is None:
        fecha_inicio = certificado.not_valid_before.replace(tzinfo=dt_timezone.utc)

    fecha_vencimiento = getattr(certificado, 'not_valid_after_utc', None)
    if fecha_vencimiento is None:
        fecha_vencimiento = certificado.not_valid_after.replace(tzinfo=dt_timezone.utc)

    ahora = datetime.now(dt_timezone.utc)
    esta_vencido = fecha_vencimiento <= ahora

    if esta_vencido and not permitir_vencido:
        fecha_txt = fecha_vencimiento.strftime('%d/%m/%Y %H:%M UTC')
        raise CertificadoInvalidoError(
            f'El certificado electrónico ya expiró el {fecha_txt}. Sube una firma vigente.'
        )

    titular = _extraer_cn_o_rfc4514(certificado.subject)[:300]
    entidad_emisora = _extraer_cn_o_rfc4514(certificado.issuer)[:300]

    return {
        'fecha_inicio': fecha_inicio,
        'fecha_vencimiento': fecha_vencimiento,
        'titular': titular,
        'entidad_emisora': entidad_emisora,
        'vencido': esta_vencido,
    }


def procesar_logo_emisor(
    archivo_bytes: bytes,
    *,
    max_ancho: int = 600,
    max_alto: int = 300,
    max_bytes: int = 150 * 1024,
) -> tuple[bytes, str]:
    """
    Valida, redimensiona y optimiza el logo de un emisor en memoria para
    almacenarlo en PostgreSQL (BinaryField) con tamano acotado (<= 150 KB)
    y compatibilidad directa con ReportLab (PNG o JPEG).
    """
    if not archivo_bytes:
        raise LogoInvalidoError('El archivo de imagen está vacío.')

    if len(archivo_bytes) > 5 * 1024 * 1024:
        raise LogoInvalidoError('La imagen original supera el límite permitido de 5 MB.')

    try:
        with Image.open(io.BytesIO(archivo_bytes)) as img_verif:
            img_verif.verify()
        img = Image.open(io.BytesIO(archivo_bytes))
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise LogoInvalidoError(
            'El archivo subido no es una imagen válida. Usa PNG, JPG o WEBP.'
        ) from exc

    tiene_transparencia = (
        img.mode in ('RGBA', 'LA')
        or (img.mode == 'P' and 'transparency' in img.info)
    )

    img = img.convert('RGBA' if tiene_transparencia else 'RGB')
    img.thumbnail((max_ancho, max_alto), Image.Resampling.LANCZOS)

    # Si tiene transparencia intentamos PNG optimizado primero
    if tiene_transparencia:
        buf_png = io.BytesIO()
        img.save(buf_png, format='PNG', optimize=True)
        datos_png = buf_png.getvalue()
        if len(datos_png) <= max_bytes:
            return datos_png, 'image/png'

        # Si el PNG sigue superando max_bytes, aplanamos sobre fondo blanco a JPEG
        fondo = Image.new('RGB', img.size, (255, 255, 255))
        fondo.paste(img, mask=img.split()[3])
        img = fondo

    for calidad in (85, 75, 65, 50):
        buf_jpg = io.BytesIO()
        img.save(buf_jpg, format='JPEG', quality=calidad, optimize=True)
        datos_jpg = buf_jpg.getvalue()
        if len(datos_jpg) <= max_bytes:
            return datos_jpg, 'image/jpeg'

    # Ultimo recurso: reducir dimensiones al 70%
    nuevo_tamano = (max(1, int(img.width * 0.7)), max(1, int(img.height * 0.7)))
    img_reducida = img.resize(nuevo_tamano, Image.Resampling.LANCZOS)
    buf_final = io.BytesIO()
    img_reducida.save(buf_final, format='JPEG', quality=65, optimize=True)
    datos_final = buf_final.getvalue()

    if len(datos_final) > max_bytes:
        raise LogoInvalidoError(
            'No fue posible comprimir el logo por debajo de 150 KB. Usa una imagen más liviana.'
        )

    return datos_final, 'image/jpeg'
