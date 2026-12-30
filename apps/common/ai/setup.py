"""Private, server-rendered provider setup. URLs never contain credentials."""
import asyncio
import re
from contextlib import aclosing

from asgiref.sync import async_to_sync
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from apps.agents.models import AIConnection

from .credentials import ConnectionProblem, cipher, encrypt_key, resolve_credential
from .provider import ProviderProblem
from .providers import INTEGRATIONS, PROVIDERS, get_provider, stream_provider


CREDENTIAL_PREFIXES = ("sk-",) + tuple(
    prefix for integration in INTEGRATIONS.values() for prefix in integration.credential_prefixes
)


class ConnectionForm(forms.Form):
    api_key = forms.CharField(
        max_length=4096, min_length=8,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "spellcheck": "false"}),
    )
    models = forms.CharField(
        label="Model IDs", max_length=3000, widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}),
        help_text="Enter up to 20 IDs, separated by commas or new lines. The first is used for connection checks.",
    )
    enabled = forms.BooleanField(required=False, initial=True, label="Available in my projects")

    def __init__(self, *args, provider, connection, **kwargs):
        self.provider = provider
        super().__init__(*args, **kwargs)
        key = self.fields["api_key"]
        key.label = get_provider(provider).key_label
        if connection:
            key.required = False
            key.widget.attrs["placeholder"] = "Leave blank to keep the saved credential"
            self.initial.update(models="\n".join(connection.model_ids), enabled=connection.enabled)

    def clean_api_key(self):
        token = self.cleaned_data["api_key"]
        if token and not re.fullmatch(r"[!-~]+", token):
            raise forms.ValidationError("Enter the credential without spaces or line breaks.")
        for provider, integration in INTEGRATIONS.items():
            if self.provider != provider and token.startswith(integration.credential_prefixes):
                raise forms.ValidationError("This credential appears to belong to another provider.")
        validate_token = get_provider(self.provider).validate_token
        if token and validate_token and (problem := validate_token(token)):
            raise forms.ValidationError(problem)
        return token

    def clean_models(self):
        ids = list(dict.fromkeys(value.strip() for value in re.split(r"[,\n]", self.cleaned_data["models"]) if value.strip()))
        if self.cleaned_data.get("api_key") in ids or not 1 <= len(ids) <= 20 or any(
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,119}", name)
            or name.startswith(CREDENTIAL_PREFIXES)
            for name in ids
        ):
            raise forms.ValidationError("Enter valid model IDs only. Put credentials in the password field.")
        return ids


@sensitive_variables()
@transaction.atomic
def save_connection(user, provider, values):
    details = {"model_ids": values["models"], "enabled": values["enabled"]}
    if values["api_key"]:
        details["encrypted_key"] = encrypt_key(user, provider, values["api_key"])
        AIConnection.objects.update_or_create(owner=user, provider=provider, defaults=details)
    else:
        row = AIConnection.objects.select_for_update().filter(owner=user, provider=provider).first()
        if row is None:
            raise ConnectionProblem("The connection was removed. Enter a credential to create it again.")
        row.enabled, row.model_ids = details["enabled"], details["model_ids"]
        row.save(update_fields=["enabled", "model_ids", "updated_at"])


async def check_access(provider, model, credential):
    # Deliberately omit history, attachments, project context and skill text.
    received = False
    async with asyncio.timeout(get_provider(provider).check_timeout):
        async with aclosing(stream_provider(
            provider, model, "Answer briefly.", "Reply with OK.", credential,
        )) as events:
            async for kind, value in events:
                if kind == "delta" and value.strip():
                    received = True
    if not received:
        raise ProviderProblem("No text was received from this model.")


@never_cache
@login_required
@sensitive_post_parameters("api_key")
@sensitive_variables()
@require_http_methods(["GET", "POST"])
def ai_setup(request, provider="openai"):
    user = request.user
    if not user.is_active or not user.email_verified_at:
        raise PermissionDenied
    if provider not in PROVIDERS:
        raise Http404
    integration = get_provider(provider)
    rows = {row.provider: row for row in user.ai_connections.defer("encrypted_key")}
    current = rows.get(provider)
    action = request.POST.get("action") if request.method == "POST" else None
    form = ConnectionForm(
        request.POST if action == "save" else None, provider=provider, connection=current,
    )
    problem = ""
    if action == "remove" and current:
        current.delete()
        messages.success(request, "Saved credential removed. Revoke the token at the provider if needed.")
        return redirect("ai-provider", provider=provider)
    try:
        if not settings.AI_ASSISTANT_ENABLED:
            raise ConnectionProblem("AI assistance is disabled on this installation.")
        cipher()
        if action == "save" and form.is_valid():
            save_connection(user, provider, form.cleaned_data)
            messages.success(request, f"{PROVIDERS[provider]} settings saved for your account.")
            return redirect("ai-provider", provider=provider)
        if action == "check" and current and current.enabled:
            if not cache.add(f"ai-check:{user.pk}:{provider}", True, timeout=15):
                raise ConnectionProblem("Wait 15 seconds between checks.")
            model = current.model_ids[0]
            credential = resolve_credential(user, provider, model)
            async_to_sync(check_access)(provider, model, credential)
            messages.success(request, f"{PROVIDERS[provider]} responded using {model}.")
            return redirect("ai-provider", provider=provider)
    except (ConnectionProblem, ProviderProblem) as error:
        problem = str(error)
    except TimeoutError:
        problem = "The connection timed out. Check your model and try again."
    return render(request, "accounts/ai_setup.html", {
        "form": form, "current": current, "problem": problem, "provider": provider,
        "provider_name": PROVIDERS[provider], "hint": integration.setup_hint, "key_url": integration.key_url,
        "providers": [
            (key, label, "Enabled" if rows[key].enabled else "Disabled") if key in rows else (key, label, "Add")
            for key, label in PROVIDERS.items()
        ],
    })
