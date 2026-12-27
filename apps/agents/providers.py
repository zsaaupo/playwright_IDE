import json

import httpx

from django.conf import settings

PROVIDERS = {"openai": "OpenAI", "anthropic": "Anthropic"}


class ProviderProblem(Exception):
    pass


def available_models():
    if not settings.AI_ASSISTANT_ENABLED or not settings.AI_PLAYWRIGHT_SKILL:
        return {}
    return {
        name: list(dict.fromkeys(config["models"]))
        for name, config in settings.AI_PROVIDERS.items()
        if name in PROVIDERS and config["key"] and config["models"]
    }


def provider_request(provider, model, instructions, context):
    key = settings.AI_PROVIDERS[provider]["key"]
    if provider == "openai":
        return "https://api.openai.com/v1/responses", {"Authorization": f"Bearer {key}"}, {
            "model": model, "instructions": instructions, "input": context, "stream": True,
            "max_output_tokens": 8192, "store": False,
        }
    return "https://api.anthropic.com/v1/messages", {
        "x-api-key": key, "anthropic-version": "2023-06-01",
    }, {
        "model": model, "system": instructions, "messages": [{"role": "user", "content": context}],
        "max_tokens": 8192, "stream": True,
    }


async def stream_provider(provider, model, instructions, context):
    endpoint, headers, body = provider_request(provider, model, instructions, context)
    usage = {}
    stop_reason = None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=10), trust_env=False) as client:
            async with client.stream("POST", endpoint, headers=headers, json=body) as response:
                if response.status_code >= 400:
                    raise ProviderProblem(f"The configured provider returned HTTP {response.status_code}.")
                async for line in response.aiter_lines():
                    if not line.startswith("data: ") or line == "data: [DONE]":
                        continue
                    if len(line) > 512 * 1024:
                        raise ProviderProblem("The provider sent an oversized event.")
                    event = json.loads(line[6:])
                    kind = event["type"]
                    if kind in {"error", "response.failed", "response.incomplete", "response.refusal.delta"}:
                        raise ProviderProblem("The provider did not complete the response.")
                    if provider == "openai":
                        if kind == "response.output_text.delta":
                            yield "delta", event["delta"]
                        elif kind == "response.completed":
                            yield "usage", event["response"].get("usage") or {}
                            return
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
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        raise ProviderProblem("The provider connection was interrupted.") from error
    raise ProviderProblem("The provider stream ended before completion.")
