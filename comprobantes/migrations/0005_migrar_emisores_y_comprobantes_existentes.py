from django.db import migrations


def migrar_datos_multi_emisor(apps, schema_editor):
    Emisor = apps.get_model('emisores', 'Emisor')
    Establecimiento = apps.get_model('emisores', 'Establecimiento')
    PuntoEmision = apps.get_model('emisores', 'PuntoEmision')
    Comprobante = apps.get_model('comprobantes', 'Comprobante')

    for emisor in Emisor.objects.all():
        campos_emisor_modificados = []

        if emisor.es_rimpe_emprendedor and emisor.regimen == 'GENERAL':
            emisor.regimen = 'RIMPE_EMPRENDEDOR'
            campos_emisor_modificados.append('regimen')

        # Intento oportunista de poblar metadatos del certificado .p12 existente
        if (
            emisor.certificado_p12
            and emisor.certificado_password_cifrada
            and not emisor.certificado_vencimiento
        ):
            try:
                from core.crypto import descifrar_bytes, descifrar_texto
                from emisores.services import validar_y_extraer_p12

                p12_raw = descifrar_bytes(bytes(emisor.certificado_p12))
                pwd_raw = descifrar_texto(emisor.certificado_password_cifrada)
                meta = validar_y_extraer_p12(p12_raw, pwd_raw, permitir_vencido=True)
                emisor.certificado_vencimiento = meta['fecha_vencimiento']
                emisor.certificado_titular = meta['titular']
                emisor.certificado_emisor_ca = meta['entidad_emisora']
                campos_emisor_modificados.extend([
                    'certificado_vencimiento',
                    'certificado_titular',
                    'certificado_emisor_ca',
                ])
            except Exception:
                # Si FERNET_MASTER_KEY no esta disponible durante build o es un mock, no bloquea
                pass

        if campos_emisor_modificados:
            emisor.save(update_fields=campos_emisor_modificados)

        cod_estab = (emisor.codigo_establecimiento or '001').zfill(3)[:3]
        cod_pto = (emisor.codigo_punto_emision or '001').zfill(3)[:3]
        dir_estab = (
            emisor.direccion_establecimiento
            or emisor.direccion_matriz
            or 'Dirección Matriz'
        )

        estab, _ = Establecimiento.objects.get_or_create(
            emisor=emisor,
            codigo=cod_estab,
            defaults={
                'nombre': emisor.nombre_comercial or 'Matriz',
                'direccion': dir_estab,
                'activo': True,
            },
        )

        secuenciales_existentes = [
            int(s)
            for s in Comprobante.objects.filter(emisor=emisor).values_list('secuencial', flat=True)
            if s and s.isdigit()
        ]
        max_emitido = max(secuenciales_existentes, default=0)
        if max_emitido > 0 or emisor.secuencial_factura > 1:
            proximo_secuencial = max(emisor.secuencial_factura, max_emitido) + 1
        else:
            proximo_secuencial = 1

        punto, _ = PuntoEmision.objects.get_or_create(
            establecimiento=estab,
            codigo=cod_pto,
            defaults={
                'descripcion': 'Punto de emisión principal',
                'secuencial_siguiente': proximo_secuencial,
                'es_principal': True,
                'activo': True,
            },
        )

        # Backfill de snapshot en comprobantes historicos de este emisor
        Comprobante.objects.filter(
            emisor=emisor,
            codigo_establecimiento='',
        ).update(
            punto_emision=punto,
            codigo_establecimiento=cod_estab,
            codigo_punto_emision=cod_pto,
            direccion_establecimiento=dir_estab,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('emisores', '0003_emisor_certificado_emisor_ca_and_more'),
        ('comprobantes', '0004_comprobante_codigo_establecimiento_and_more'),
    ]

    operations = [
        migrations.RunPython(
            migrar_datos_multi_emisor,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
