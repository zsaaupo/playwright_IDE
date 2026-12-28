import asyncio
import json
import logging
import random
import time
from contextlib import aclosing
from email.utils import parsedate_to_datetime

import httpx
from django.views.decorators.debug import sensitive_variables

from .copilot import stream_copilot
from .models import AIConnection

PROVIDERS = dict(AIConnection.Provider.choices)
# Even a short Helium reply can take roughly 150 seconds before the first token.
GEMINI_IDLE_SECONDS = 210
logger = logging.getLogger(__name__)


class ProviderProblem(Exception):
    pass


class TemporaryProblem(ProviderProblem):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


def retry_delay(header, attempt):
    delay = 2 ** attempt + random.random()
    if not header:
        return delay
    try:
        seconds = int(header) if header.isdecimal() else parsedate_to_datetime(header).timestamp() - time.time()
    except (ValueError, TypeError, OverflowError, OSError):
        return delay
    return max(seconds, delay)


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
def provider_request(provider, model, instructions, context, credential):
    key = credential.token
    if provider == "gemini":
        return "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {
            "Authorization": f"Bearer {key}",
        }, {
            "model": model, "stream": True, "max_tokens": 8192,
            **({"reasoning_effort": "low"} if model == "gemini-helium" else {}),
            "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": context}],
        }
    if provider == "openai":
        return "https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"}, {
            "model": model, "instructions": instructions, "input": context, "stream": True,
            "max_output_tokens": 8192, "store": False,
        }
    if provider != "anthropic":
        raise ProviderProblem("Unsupported provider.")
    return "https://api.anthropic.com/v1/messages", {
        "x-api-key": key, "anthropic-version": "2023-06-01",
    }, {
        "model": model, "system": instructions, "messages": [{"role": "user", "content": context}],
        "max_tokens": 8192, "stream": True,
    }


async def stream_provider(provider, model, instructions, context, credential):
    if provider == "github":
        try:
            async with aclosing(stream_copilot(credential, model, instructions, context)) as events:
                async for event in events:
                    yield event
        except Exception:
            raise ProviderProblem("Copilot could not complete the request. Check token permissions, model access and runtime installation.") from None
        return
    # Only replay explicit unavailability or a failure to establish a connection.
    # A read timeout can already represent a billable generation.
    started = False
    for attempt in range(3):
        try:
            async with aclosing(stream_http(provider, model, instructions, context, credential)) as events:
                async for kind, value in events:
                    if kind == "delta":
                        started = True
                    yield kind, value
            return
        except TemporaryProblem as error:
            if provider != "gemini" or started or attempt == 2:
                raise
            delay = retry_delay(error.retry_after, attempt)
            if delay > 15:
                raise
            yield "activity", f"Gemini is temporarily unavailable. Retrying in {delay:.1f}s ({attempt + 1}/2)…"
            await asyncio.sleep(delay)
            yield "activity", "Waiting for Gemini…"


async def stream_http(provider, model, instructions, context, credential):
    endpoint, headers, body = provider_request(provider, model, instructions, context, credential)
    usage = {}
    stop_reason = None
    try:
        timeout = httpx.Timeout(45, connect=10, read=GEMINI_IDLE_SECONDS if provider == "gemini" else 45)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream("POST", endpoint, headers=headers, json=body) as response:
                if response.status_code >= 400:
                    if provider == "openai":
                        try:
                            event = json.loads(await response.aread())
                        except ValueError:
                            event = {}
                        raise openai_problem(event, status=response.status_code)
                    if response.status_code in (401, 403):
                        raise ProviderProblem("Access denied. Check your credential and model permissions in AI setup.")
                    if response.status_code == 429:
                        if provider == "gemini":
                            raise ProviderProblem(
                                f"Gemini {model} returned HTTP 429. Check this model's quota in Google AI Studio, "
                                "wait for the limit to reset, or select another available model."
                            )
                        raise ProviderProblem("Provider rate limit or quota reached. Check your plan or try later.")
                    if provider == "gemini" and response.status_code in (502, 503, 504):
                        raise TemporaryProblem(
                            f"Gemini is temporarily unavailable (HTTP {response.status_code}). Try again later.",
                            response.headers.get("Retry-After"),
                        )
                    raise ProviderProblem(f"The configured provider returned HTTP {response.status_code}.")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    if len(line) > 512 * 1024:
                        raise ProviderProblem("The provider sent an oversized event.")
                    payload = line[5:].strip()
                    if not payload:
                        continue
                    if payload == "[DONE]":
                        break
                    event = json.loads(payload)
                    if provider == "gemini":
                        if error := event.get("error"):
                            if isinstance(error, dict) and error.get("code") in (502, 503, 504):
                                raise TemporaryProblem("Gemini is temporarily unavailable. Try again later.")
                            raise ProviderProblem("Gemini could not complete this request.")
                        if counts := event.get("usage"):
                            usage = {"input_tokens": counts.get("prompt_tokens"), "output_tokens": counts.get("completion_tokens")}
                        for choice in event.get("choices") or []:
                            if text := (choice.get("delta") or {}).get("content"):
                                if not isinstance(text, str):
                                    raise ProviderProblem("Gemini sent an unsupported response format.")
                                yield "delta", text
                            stop_reason = choice.get("finish_reason") or stop_reason
                        if stop_reason == "length":
                            raise ProviderProblem("Gemini reached its output limit. Ask for a smaller change.")
                        if stop_reason == "content_filter":
                            raise ProviderProblem("Gemini stopped the response because of a content filter.")
                        if stop_reason == "stop":
                            yield "usage", usage
                            return
                        continue
                    kind = event["type"]
                    if provider == "openai":
                        if kind in {"error", "response.failed", "response.incomplete",
                                    "response.refusal.delta", "response.refusal.done"}:
                            raise openai_problem(event)
                        if kind == "response.output_text.delta":
                            yield "delta", event["delta"]
                        elif kind == "response.completed":
                            yield "usage", event["response"].get("usage") or {}
                            return
                    elif kind == "error":
                        raise ProviderProblem("Anthropic reported an error while streaming the response.")
                    elif kind == "content_block_delta" and event["delta"]["type"] == "text_delta":
                        yield "delta", event["delta"]["text"]
                    elif kind == "message_start":
                        usage.update(event["message"].get("usage") or {})
                    elif kind == "message_delta":
                        stop_reason = event["delta"].get("stop_reason") or stop_reason
                        usage.update(event.get("usage") or {})
                    elif kind == "message_stop":
                        if stop_reason != "end_turn":
                            raise ProviderProblem("The provider did not finish generating the proposal.")
                        yield "usage", usage
                        return
    except (httpx.ConnectTimeout, httpx.ConnectError):
        raise TemporaryProblem("Could not connect to the provider. Check network access and try again.") from None
    except httpx.ReadTimeout:
        raise ProviderProblem(f"The provider sent no data for {timeout.read:g} seconds. Try later or select another model.") from None
    except httpx.HTTPError as error:
        logger.warning("%s stream transport error (%s)", provider, type(error).__name__)
        raise ProviderProblem("The network connection to the provider dropped before completion.") from None
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        logger.warning("%s stream format error (%s)", provider, type(error).__name__)
        raise ProviderProblem("The provider sent an unreadable streaming response.") from None
    raise ProviderProblem("The provider stream ended before completion.")
