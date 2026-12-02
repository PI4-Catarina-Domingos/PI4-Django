
import hashlib
from datetime import timedelta

from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.models import AuthSession, PI4User, UserRole


class PI4AuthenticatedUser:
    """
    Representa um utilizador autenticado da aplicação PI4.
    Não altera nem substitui o modelo de utilizador existente.
    """

    def __init__(self, user, role):
        self.user = user
        self.id = user.id
        self.email = user.email
        self.display_name = user.display_name
        self.role = role
        self.is_authenticated = True
        self.is_anonymous = False


class PI4TokenAuthentication(BaseAuthentication):
    """
    Autenticação através de tokens opacos armazenados como SHA-256.
    """

    keyword = "Bearer"

    def authenticate(self, request):
        header = request.headers.get("Authorization", "")

        if not header:
            return None

        parts = header.split()

        if len(parts) != 2 or parts[0].lower() != self.keyword.lower():
            raise AuthenticationFailed("Cabeçalho de autenticação inválido.")

        raw_token = parts[1]

        if len(raw_token) < 32 or len(raw_token) > 256:
            raise AuthenticationFailed("Token inválido.")

        token_hash = hashlib.sha256(
            raw_token.encode("utf-8")
        ).hexdigest()

        now = timezone.now()

        session = (
            AuthSession.objects
            .select_related("user")
            .filter(
                token_hash=token_hash,
                revoked_at__isnull=True,
                expires_at__gt=now,
                user__active=True,
            )
            .first()
        )

        if session is None:
            raise AuthenticationFailed("Sessão inválida ou expirada.")

        try:
            role = UserRole.objects.get(user=session.user).role_code
        except UserRole.DoesNotExist:
            raise AuthenticationFailed("Utilizador sem perfil definido.")

        authenticated_user = PI4AuthenticatedUser(
            session.user,
            role,
        )

        return authenticated_user, raw_token
