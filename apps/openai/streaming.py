import json

from django.views.decorators.debug import sensitive_variables

from apps.common.ai.http import event_stream
from apps.common.ai.provider import Provider, ProviderProblem


OPENAI_ERRORS = {
    "invalid_api_key": "The API key was rejected. Replace it in AI setup.",
    "model_not_found": "The model is missing or inaccessible to this key. Check the model ID and project access.",
    "insufficient_permissions": "The key lacks permission for this request. Check the project's key permissions.",
    "credit_balance_exhausted": "The API credit balance for this request is exhausted. Check API billing.",
    "insufficient_quota": "API quota is unavailable. Check the API project's billing and usage limits.",
    "billing_hard_limit_reached": "The API billing limit was reached. Check the project's billing settings.",
    "organization_spend_limit_exceeded": "The API organization reached its spending limit.",
    "organization_usage_limit_exceeded": "The API organization reached its usage limit.",
    "project_spend_limit_exceeded": "The API project reached its spending limit.",
    "api_key_spend_limit_exceeded": "The API key reached its spending limit.",
    "rate_limit_exceeded": "The request or token rate limit was reached. Check API rate limits.",
    "rate_limit_error": "The provider asked you to slow down. Wait before trying again.",
    "slow_down": "The provider asked you to slow down. Wait before trying again.",
    "context_length_exceeded": "The request is too long. Reduce the attached context.",
    "max_output_tokens": "The output limit was reached before the response finished. Ask for a smaller change.",
    "content_filter": "The response was stopped by a content filter.",
    "invalid_prompt": "The provider rejected the input. Review the prompt and attached context.",
    "unsupported_parameter": "This model does not support a parameter in the request.",
    "server_error": "The provider reported an internal server error.",
    "server_is_overloaded": "The selected model is temporarily overloaded.",
    "invalid_request_error": "The provider rejected the request. Check model compatibility and input.",
}


def openai_problem(event, *, status=None):
    """Interpret Responses API errors without echoing raw messages, prompts or keys."""
    if not isinstance(event, dict):
        event = {}
    kind = event.get("type")
    if kind in ("response.refusal.delta", "response.refusal.done"):
        return ProviderProblem("OpenAI declined this request. No changes were applied.")
    response = event.get("response") or {}
    error = response.get("error") or event.get("error") or event
    details = response.get("incomplete_details") or {}
    for code in (details.get("reason"), error.get("code"), error.get("type")):
        if isinstance(code, str) and code in OPENAI_ERRORS:
            return ProviderProblem(f"OpenAI ({code}) — {OPENAI_ERRORS[code]}")
    if status is not None:
        hint = {
            401: "Check the API key in AI setup.",
            403: "Check project and model permissions.",
            404: "Check the selected model and endpoint.",
            429: "Check API billing and rate limits.",
        }.get(status, "Check the API project and request configuration.")
        return ProviderProblem(f"OpenAI returned HTTP {status}. {hint}")
    if kind == "response.incomplete":
        return ProviderProblem("OpenAI stopped before completing its response.")
    return ProviderProblem("OpenAI reported a streaming error without a recognized error code.")


@sensitive_variables()
def request_data(model, instructions, context, credential):
    return {"Authorization": f"Bearer {credential.token}"}, {
        "model": model, "instructions": instructions, "input": context, "stream": True,
        "max_output_tokens": 8192, "store": False,
    }


async def on_http_error(response):
    try:
        event = json.loads(await response.aread())
    except ValueError:
        event = {}
    return openai_problem(event, status=response.status_code)


async def stream(model, instructions, context, credential):
    headers, body = request_data(model, instructions, context, credential)
    async with event_stream(
        "openai", "https://api.openai.com/v1/responses", headers, body, on_http_error,
    ) as events:
        async for event in events:
            kind = event["type"]
            if kind in {
                "error", "response.failed", "response.incomplete", "response.refusal.delta", "response.refusal.done",
            }:
                raise openai_problem(event)
            if kind == "response.output_text.delta":
                yield "delta", event["delta"]
            elif kind == "response.completed":
                yield "usage", event["response"].get("usage") or {}
                return


INTEGRATION = Provider(
    stream=stream,
    key_label="OpenAI API key",
    setup_hint="Use model IDs with access to the Responses API.",
    key_url="https://platform.openai.com/api-keys",
    credential_prefixes=("sk-proj-",),
)
