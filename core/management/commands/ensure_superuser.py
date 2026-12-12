from decouple import config
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db.models import Q


class Command(BaseCommand):
    help = (
        'Crea o asegura de forma idempotente el usuario Superadmin a partir de '
        'las variables de entorno DJANGO_SUPERUSER_USERNAME, '
        'DJANGO_SUPERUSER_EMAIL y DJANGO_SUPERUSER_PASSWORD (ideal para Render Free).'
    )

    def handle(self, *args, **options):
        User = get_user_model()

        username = (config('DJANGO_SUPERUSER_USERNAME', default='') or '').strip()
        email = (config('DJANGO_SUPERUSER_EMAIL', default='') or '').strip()
        password = config('DJANGO_SUPERUSER_PASSWORD', default='') or ''
        reset_password = config('DJANGO_SUPERUSER_RESET_PASSWORD', default=False, cast=bool)

        if not username or not password:
            self.stdout.write(
                'ensure_superuser: DJANGO_SUPERUSER_USERNAME o DJANGO_SUPERUSER_PASSWORD '
                'no están definidas; se omite sin cambios.'
            )
            return

        filtro = Q(username__iexact=username)
        if email:
            filtro |= Q(email__iexact=email)

        usuario = User.objects.filter(filtro).order_by('id').first()

        if usuario is None:
            User.objects.create_superuser(
                username=username,
                email=email,
                password=password,
            )
            self.stdout.write(
                self.style.SUCCESS(f"ensure_superuser: Superusuario '{username}' creado exitosamente.")
            )
            return

        campos_modificados = []
        if not usuario.is_superuser:
            usuario.is_superuser = True
            campos_modificados.append('is_superuser')
        if not usuario.is_staff:
            usuario.is_staff = True
            campos_modificados.append('is_staff')
        if not usuario.is_active:
            usuario.is_active = True
            campos_modificados.append('is_active')
        if email and not usuario.email:
            usuario.email = email
            campos_modificados.append('email')

        if reset_password:
            usuario.set_password(password)
            usuario.save()
            self.stdout.write(
                self.style.SUCCESS(
                    f"ensure_superuser: Contraseña y permisos de '{usuario.username}' actualizados."
                )
            )
            return

        if campos_modificados:
            usuario.save(update_fields=campos_modificados)
            self.stdout.write(
                self.style.SUCCESS(
                    f"ensure_superuser: Permisos de superusuario asegurados para '{usuario.username}'."
                )
            )
        else:
            self.stdout.write(
                f"ensure_superuser: El superusuario '{usuario.username}' ya existe; sin cambios."
            )
