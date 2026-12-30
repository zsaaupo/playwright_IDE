"""Only the setup form writes credentials. Resolve keys at dispatch, outside chat history."""
import json
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from apps.agents.models import AIConnection


class ConnectionProblem(Exception):
    pass


@dataclass(frozen=True)
class Credential:
    token: str = field(repr=False)


def cipher():
    try:
        return Fernet(settings.AI_ENCRYPTION_KEY)
    except (TypeError, ValueError):
        raise ConnectionProblem("The server needs a valid EQA_AI_ENCRYPTION_KEY. See the AI setup guide.") from None


@sensitive_variables()
def encrypt_key(owner, provider, token):
    payload = json.dumps([str(owner.pk), provider, token]).encode("utf-8")
    return cipher().encrypt(payload).decode("ascii")


def available_models(user):
    if not settings.AI_ASSISTANT_ENABLED:
        return {}
    if not settings.AI_ENCRYPTION_KEY:
        return {}
    rows = AIConnection.objects.filter(owner=user, enabled=True).order_by("provider")
    return dict(rows.values_list("provider", "model_ids"))


@sensitive_variables()
def resolve_credential(user, provider, model):
    if not settings.AI_ASSISTANT_ENABLED:
        raise ConnectionProblem("The assistant is disabled on this server.")
    connection = AIConnection.objects.filter(
        owner=user, owner__is_active=True, owner__email_verified_at__isnull=False,
        provider=provider, enabled=True,
    ).first()
    if not connection or model not in connection.model_ids:
        raise ConnectionProblem("Select an enabled model from your AI setup.")
    try:
        owner_id, stored_provider, token = json.loads(cipher().decrypt(connection.encrypted_key.encode("ascii")))
        if owner_id != str(user.pk) or stored_provider != provider or not isinstance(token, str) or not token:
            raise ValueError
    except (InvalidToken, ValueError, TypeError):
        raise ConnectionProblem("Cannot unlock this connection. Restore the encryption key or replace your API key.") from None
    return Credential(token)
