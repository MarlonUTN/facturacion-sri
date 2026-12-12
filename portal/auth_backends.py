from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q

User = get_user_model()


class UsernameOrEmailBackend(ModelBackend):
    """
    Permite iniciar sesion tanto con el nombre de usuario como con el
    correo electronico asignado por el Superadmin.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        identificador = (username or kwargs.get(User.USERNAME_FIELD) or '').strip()
        if not identificador or password is None:
            return None

        candidatos = User.objects.filter(
            Q(username__iexact=identificador) | Q(email__iexact=identificador)
        ).order_by('id')

        for user in candidatos:
            if user.check_password(password) and self.user_can_authenticate(user):
                return user
        return None
